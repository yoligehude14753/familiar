// 启动连接遮罩（三端统一整页状态规范，onboarding-empty §8 / chat-status S10）：本次运行从没连上过时盖在主框架上，居中显示 PageState
// 连接中 / 暂时连不上（+ 立即重试）/ 没联网；连上一次后淡出（opacity 1→0 / MuseDuration.standard 260ms），底下主界面 scale .98→1 同时进，之后断线只走 ConnBanner 横条。
// 用法：MainActivity 里 ConnectGate { MainScaffold(...) }。依赖 Graph.client.state、ConnectivityManager；判定用 connUnreachable，门槛是启动页那组（15 s / 3 次，CONN_LAUNCH_*）。
package dev.yoli.pam.ui

import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.EnterTransition
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.FastOutLinearInEasing
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeOut
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.compositionLocalOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.compose.material3.Text
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.diag.AppLog
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.tr
import kotlinx.coroutines.delay

/** 「重新登录」什么时候给：有登录会话、而且已经判定连不上（连接中、没联网时不给，免得手快点掉会话） */
fun showRelogin(hasSession: Boolean, unreachable: Boolean): Boolean = hasSession && unreachable

/** 试过的线路一行一条，最多 6 条；地址里不带令牌，照原样写 */
fun triedLines(tried: List<String>): String = tried.distinct().take(6).joinToString("\n") { "· $it" }

/** 遮罩盖着时为 true：ConnBanner 不再重复显示（也不重复读屏） */
val LocalConnectCover = compositionLocalOf { false }

@Composable
fun ConnectGate(content: @Composable () -> Unit) {
    val g = LocalGraph.current
    val ctx = LocalContext.current
    val conn by g.client.state.collectAsStateWithLifecycle()
    val up = conn is ConnState.Connected
    var everUp by rememberSaveable { mutableStateOf(up) }
    LaunchedEffect(up) { if (up) everUp = true }
    val reduce = LocalReduceMotion.current
    // 主界面：遮罩退出时 scale .98→1（减弱动态不缩放）
    val scale = remember { Animatable(if (everUp || reduce) 1f else .98f) }
    LaunchedEffect(everUp) { if (everUp && scale.value != 1f) scale.animateTo(1f, tween(MuseDuration.standard, easing = FastOutLinearInEasing)) }
    Box(Modifier.fillMaxSize()) {
        CompositionLocalProvider(LocalConnectCover provides !everUp) {
            Box(Modifier.fillMaxSize().graphicsLayer { scaleX = scale.value; scaleY = scale.value }) { content() }
        }
        AnimatedVisibility(!everUp, enter = EnterTransition.None, exit = fadeOut(tween(MuseDuration.standard, easing = FastOutLinearInEasing))) {
            var since by remember { mutableLongStateOf(System.currentTimeMillis()) }
            var tick by remember { mutableIntStateOf(0) }
            LaunchedEffect(Unit) { while (true) { delay(1000); tick++ } }
            val online = remember(tick) {
                val cm = ctx.getSystemService(ConnectivityManager::class.java)
                cm?.activeNetwork?.let { cm.getNetworkCapabilities(it)?.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET) } == true
            }
            // 点「立即重试」时连接循环可能还停在上一轮（state 仍是旧的 attempt≥3），按旧状态判会马上又显示连不上：
            // 记下点击那一刻的 state 对象，循环换出新状态之前一律当作刚开始连接
            var staleConn by remember { mutableStateOf<ConnState?>(null) }
            val effective = if (staleConn != null && conn === staleConn) ConnState.Connecting(0) else conn
            // 进了「连不上」就一直保持，直到连上或用户点重试（不在连接中 / 连不上之间来回跳）
            var stuck by remember { mutableStateOf(false) }
            val waited = System.currentTimeMillis() - since
            // 「连接中」至少显示 3 s（启动和点「立即重试」后都是）：地址直接不可达时 3 次失败只要 1 s 多，不设下限点了重试看不出有反应
            if (online && waited >= 3000 && connUnreachable(effective, waited, CONN_LAUNCH_MS, CONN_LAUNCH_FAILS)) stuck = true
            val kind = when {
                !online -> PageKind.Offline
                stuck -> PageKind.Unreachable
                else -> PageKind.Connecting
            }
            // 关键步骤留一行日志（只有状态名）：起不来时能查出是「没网」/「连不上」/「还在连接」，不用让用户复现
            LaunchedEffect(kind) { AppLog.i("Connect", "启动遮罩显示 $kind（已等 ${waited / 1000}s，有会话=${g.store.session() != null}，有入口=${g.store.customEntry() != null}）") }
            // 底色立即盖住（同 App 底色，不会闪），内容走 PageState 自带的 300ms 宽限 + 淡入缩放
            // 吃掉所有触摸：遮罩下面的主框架已经组合好了，不拦的话空白处的点按会落到聊天页上
            Box(Modifier.fillMaxSize().background(Muse.bg).pointerInput(Unit) { awaitPointerEventScope { while (true) awaitPointerEvent().changes.forEach { it.consume() } } }) {
                // 还没有任何会话（新手机、公开包没有出厂入口）又连不上：给「扫码加入」，电脑设备页的二维码一扫就连上（user journey 6.2）
                val fresh = remember(tick) { g.store.session() == null }
                val issue by g.connIssue.collectAsStateWithLifecycle()
                val tried = connIssueTried(issue)
                val skipped = connIssueSkipped(issue)
                val restart: () -> Unit = { staleConn = conn; stuck = false; since = System.currentTimeMillis(); tick++ }
                // 这台手机从来没有登录过、Core 也不接受免登录（公网入口）：统一登录之后唯一的进场方式是一次性加入链接
                if (online && fresh && effective is ConnState.AuthFailed) {
                    PageState(PageKind.Info, tr(R.string.ci_join_needed_title), tr(R.string.ci_join_needed_body), null, actionKind = PillKind.Primary) { JoinEntry(onActed = restart) }
                } else if (online && connRejected(effective, issue)) {
                    // Core 明确拒绝了这台设备存着的登录：不是网络问题，不按「连不上」显示；说明原因，给「重新登录」+ 扫码加入
                    PageState(PageKind.Info, tr(R.string.ci_rejected_title), rejectedReason(issue), tr(R.string.ci_relogin),
                        { restart(); g.relogin() }, actionKind = PillKind.Primary) { JoinEntry(onActed = restart) }
                } else PageState(kind, onAction = if (kind == PageKind.Unreachable || kind == PageKind.Offline) ({ restart(); g.client.reconnectNow(user = true) }) else null,
                    extra = when {
                        // 连不上 / 系统报离线：列出试过的线路和各自的原因，给「换一个入口 / 重新登录」，不只是干等重试；
                        // 离线也保留同一套操作（系统离线回调可能误报，切 VPN / 局域网时别把入口全锁死）。
                        // 同时**永远保留「扫码加入」**（BUG-20）：这台手机被对方移除、换了电脑、或本来就只能用一次加入链接进场时，
                        // 扫码是唯一还进得去的路，连不上页却只给「重试」会让人彻底卡死在这一屏
                        kind == PageKind.Unreachable || kind == PageKind.Offline -> ({
                            ConnIssueTried(tried, skipped = skipped)
                            ConnIssueActions(onActed = restart) // 「换一个入口」「重新登录」在这里
                            JoinEntry(onActed = restart)
                        })
                        fresh -> ({ JoinEntry() })
                        else -> null
                    })
            }
        }
    }
}

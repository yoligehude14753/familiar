// 首启覆盖层的唯一挂载点（P0-1）：MainScaffold 里只挂这一个，其余三层由这里按阶段挂一层。
// 引导这一层是 3 步 Spotlight 预制效果导览（计划 WP-3 / WP-5，CONTRACT-1plusn §3.2），挂载门禁在 Guide.gated：
// 已连上本机/主机 && 非访客页 && onboarding.state(v2).completed === false。**模型不是门禁输入**（与 Web 同一修）：
// 装完连上就能走引导，模型门排在它后面（走完/跳过后没可用模型才出，见 ChatScreen 的 ModelGate.cardVisible）。
// 阶段与转移判据在 StartupOverlay（纯逻辑、单测覆盖），这个文件只做两件事：
//   1. 读 onboarding.state 的探针（StartupGuideProbe）：读结论 → 事件；它自己不画任何东西；
//   2. 按 StartupOverlay.layer(phase) 画当前阶段对应的那一层覆盖层 —— 同一时刻只有一层。
package dev.yoli.pam.ui

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.diag.AppLog
import dev.yoli.pam.hands.shell.ShellChannel
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.RpcException
import kotlinx.coroutines.delay

/**
 * 首启覆盖层的宿主：持有阶段，喂事件，只画当前阶段的那一层。
 *
 * 竞态在这里被结构消灭，而不是被时序补丁压住：
 * - CheckingGuide 期间 [StartupOverlay.layer] 返回 None，一层都不会画 —— 保活页、权限逐项引导没有机会抢在
 *   onboarding.state 首读之前弹出来（Android 11 / API 30 上「保活先出、引导一步未出」的根）；
 * - 引导说「走完了」之后才轮到保活 / 权限引导，先后由 [StartupOverlay] 的转移表定，不由 Composition 顺序定。
 */
@Composable
fun StartupOverlayHost(vm: ChatViewModel, onGoChat: () -> Unit = {}) {
    val g = LocalGraph.current
    val ctx = LocalContext.current
    var phase by remember { mutableStateOf(StartupOverlayPhase.CheckingGuide) }
    // 已读出来的引导投影：只有 GuideResolved / ReplayRequested 这两条事件会进 ShowingGuide，
    // 而那两条事件都是探针在同一个回调里先写好这里、再推进阶段的，所以这个初值不会被读到。
    var guide by remember { mutableStateOf(Guide.State()) }
    // 「这一趟是设置里点的重新看一遍」：走完时要把落盘的请求消掉（GuideReplay.consume），否则下次起来又重放
    var replay by remember { mutableStateOf(false) }
    var onboarded by remember { mutableStateOf(g.store.onboarded) }
    // 这一趟首启流程里导览已经收过工：之后探针再读到「还有步要看」（Core 还没落 completed 的那几拍）也不许重开，
    // 只有设置里点「重新看一遍」才认（否则走完导览会被自己重读重新弹一次）
    var closedOnce by remember { mutableStateOf(false) }
    val shellSupported = remember { ShellChannel.supported() }

    fun advance(event: StartupOverlayEvent) {
        phase = StartupOverlay.next(phase, event, keepAliveNeeded = needsKeepAliveGuide(onboarded, shellSupported))
    }

    StartupGuideProbe(
        onRead = { s, isReplay ->
            val steps = Guide.steps(s)
            when {
                // 重看请求 + 门禁没满足（还没连上 / 访客页）：**不开一轮空导览**（那样 this round 立刻 return，
                // 既不 onClosed 也不消费重看标记，之后连上了也永远不出）。标记留着，等条件齐了那一次重读再开。
                isReplay && steps.isEmpty() -> AppLog.i("guide", "点了重看引导，但导览门禁还没满足（连接 / 访客页）：等条件齐了再开")
                // 首启流程里已经走完过一轮：Core 还没落 completed 的那几拍不许自己重开
                !isReplay && closedOnce -> Unit
                else -> {
                    guide = s
                    replay = isReplay
                    advance(if (isReplay) StartupOverlayEvent.ReplayRequested else StartupOverlayEvent.GuideResolved(steps.isNotEmpty()))
                }
            }
        },
        onClosed = {
            // 旧核收起 / 另一台设备已完成：这一趟没有引导可看，按判据交给下一层
            advance(StartupOverlayEvent.GuideClosed)
        },
    )

    when (StartupOverlay.layer(phase)) {
        StartupOverlayLayer.None -> Unit
        StartupOverlayLayer.Guide -> FirstRunGuide(vm, guide, replay, onGoChat = onGoChat) {
            if (replay) { GuideReplay.consume(ctx); replay = false }
            closedOnce = true
            advance(StartupOverlayEvent.GuideClosed)
        }
        StartupOverlayLayer.KeepAlive -> KeepAliveAfterGuide {
            onboarded = true // 与 g.store.onboarded 同步：之后这一趟不再判它
            advance(StartupOverlayEvent.KeepAliveClosed)
        }
        StartupOverlayLayer.PermGuide -> PermGuideHost { advance(StartupOverlayEvent.PermGuideClosed) }
    }
}

/**
 * 首启覆盖层的读探针：只读 onboarding.state，把结论变成事件，自己不画任何东西。
 *
 * 读的时机与失败处置沿用 wave12 的 G3 结论（原样搬过来，判定函数没变）：
 * 连上才读；「旧 Core 没这个方法 / 模块关了」安静收起（交给下一层），其余按 [Guide.ReadPolicy] 在一条连接上补一次，
 * 再按 2 s → 4 s → 6 s 退避最多补三次。读出来之前阶段停在 CheckingGuide —— 这期间谁都不许弹。
 * 探针一直挂着：设置里点「重新看一遍」、连回来重读，都靠它把新结论变成同一条事件。
 */
@Composable
private fun StartupGuideProbe(onRead: (Guide.State, replay: Boolean) -> Unit, onClosed: () -> Unit) {
    val g = LocalGraph.current
    val ctx = LocalContext.current
    val conn by g.client.state.collectAsStateWithLifecycle()
    var attempt by remember { mutableIntStateOf(0) }
    // 这条连接上已经软重试过几次（GIVE_UP 之后）：换连接就清零（key = conn）
    var soft by remember(conn) { mutableIntStateOf(0) }
    val policy = remember { Guide.ReadPolicy() }
    // 设置里点了「重新看一遍引导」：一次性请求（§3 规则 3）
    val replays by GuideReplay.pending.collectAsStateWithLifecycle()

    LaunchedEffect(ctx) { GuideReplay.load(ctx) }
    LaunchedEffect(conn) { policy.onConnected() }

    // 这里以前还订阅过 models.updated 来「模型配好了再补一次门禁判定」：那条重读只在模型是门禁输入时才有意义。
    // 现在模型不是门禁输入（Guide.gated 只连上 + 非访客 + 未完成），所以模型变化不再触发重读 ——
    // 少一条不产生任何判据变化的请求，也少一组「模型变了但引导没变」的假状态。
    // 真正需要重读的时机仍然都还在：换了连接（conn 变）、首读失败按预算重试、设置里点了「重新看一遍」（replays）。

    LaunchedEffect(conn, attempt, replays, soft) {
        // 断线不读（连接遮罩负责这段时间），读不出来就一直停在 CheckingGuide
        if (conn !is ConnState.Connected) return@LaunchedEffect
        val read = try {
            guideState(g)
        } catch (e: Throwable) {
            val code = (e as? RpcException)?.code ?: e.javaClass.simpleName
            // 只有「旧 Core 没有这个方法 / 模块关了」安静；其余一律留痕，并按预算重试
            when (policy.onFailure(e)) {
                Guide.Read.UNAVAILABLE -> {
                    AppLog.i("guide", "这台 Core 没有首次打开引导（$code）：收起，不重试")
                    onClosed()
                }
                Guide.Read.RETRY -> {
                    AppLog.w("guide", "引导状态没读出来（$code），自动重试第 ${policy.attempts} 次", e)
                    attempt++ // 触发上面这个 effect 再跑一次
                }
                Guide.Read.GIVE_UP -> {
                    val n = soft + 1
                    if (n <= Guide.SOFT_RETRY) {
                        AppLog.w("guide", "引导状态没读出来（$code），${Guide.SOFT_BACKOFF_MS * n} ms 后重试（$n/${Guide.SOFT_RETRY}）", e)
                        delay(Guide.SOFT_BACKOFF_MS * n) // 退避，别把 Core 打成轮询
                        soft = n // 再触发一次（同一件事，不新增状态）
                    } else {
                        AppLog.w("guide", "引导状态退避重试 ${Guide.SOFT_RETRY} 次还是没读出来（$code），等重连再说", e)
                    }
                }
                Guide.Read.OK -> Unit // 不会发生：上面是 catch
            }
            return@LaunchedEffect
        }
        soft = 0 // 读成功：这条连接的退避计数不再有意义
        val s = if (replays) Guide.reopen(read) else read
        // completed = 这一趟没有引导可看（也包括「另一台设备已经走完」）
        if (s.completed) onClosed() else onRead(s, replays)
    }
}

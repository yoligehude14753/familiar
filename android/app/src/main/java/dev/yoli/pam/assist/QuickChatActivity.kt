// 快速对话浮层：系统默认助手手势唤起（Android 12+ 经 FamiliarSession，10–11 直接响应 ASSIST）。
// 底部卡片：头部（头像 + Familiar + 打开主要聊天 / 旁聊）、状态行、本次往来、错误行、输入框。
// 发到哪：默认主要聊天（chat.stream 不带 session_id）；「默认助手 > 旁聊中的对话」开着时第一条开新旁聊（side:true），之后都发到这条旁聊。
// 导出组件：忽略来路 intent 的全部 extra，只当“打开空浮层”。点遮罩 / 返回 / 下滑 / 离开即关闭，草稿丢弃。
package dev.yoli.pam.assist

import dev.yoli.pam.ui.FamiliarIcons
import dev.yoli.pam.R
import dev.yoli.pam.tr

import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import dev.yoli.pam.ui.enableWarmSystemBars
import androidx.activity.viewModels
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.MutableTransitionState
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.slideOutVertically
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.Orientation
import androidx.compose.foundation.gestures.draggable
import androidx.compose.foundation.gestures.rememberDraggableState
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import dev.yoli.pam.ui.ChatGutter
import dev.yoli.pam.ui.ChatLogic
import dev.yoli.pam.ui.connStatusText
import kotlinx.coroutines.delay
import android.net.NetworkCapabilities
import android.net.ConnectivityManager
import androidx.compose.ui.platform.LocalContext
import androidx.compose.runtime.setValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp
import androidx.lifecycle.ViewModel
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewModelScope
import dev.yoli.pam.App
import dev.yoli.pam.MainActivity
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.StreamV2
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.serialization.json.JsonObject
import dev.yoli.pam.service.CoreService
import dev.yoli.pam.service.Notifier
import androidx.compose.animation.core.Animatable
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.material3.Snackbar
import androidx.compose.material3.SnackbarHost
import androidx.compose.ui.platform.LocalView
import dev.yoli.pam.ui.Md
import dev.yoli.pam.ui.assistantName
import dev.yoli.pam.ui.Composer
import dev.yoli.pam.ui.Drafts
import dev.yoli.pam.ui.LocalGraph
import dev.yoli.pam.ui.LocalSnack
import dev.yoli.pam.ui.MarkdownText
import dev.yoli.pam.ui.Muse
import dev.yoli.pam.ui.MuseAvatar
import dev.yoli.pam.ui.MuseType
import dev.yoli.pam.ui.PamTheme
import dev.yoli.pam.ui.Snack
import dev.yoli.pam.ui.motion
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlin.math.roundToInt

class QuickChatActivity : ComponentActivity() {
    private val vm: QuickChatModel by viewModels()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // 每次唤起都是空输入框：上次没发出的字不带出来（DA-16）
        if (savedInstanceState == null) Drafts.put(DRAFT_KEY, "")
        enableWarmSystemBars()
        val g = App.graph
        // 新机从没连过也走 CoreClient 里的自动登录；连不上按离线处理
        if (!CoreService.running) runCatching { CoreService.start(this) }
        g.client.start()
        setContent {
            PamTheme {
                val scope = rememberCoroutineScope()
                val snack = remember { Snack(SnackbarHostState(), scope) }
                // 默认助理模块关着（docs/design/modules.md）：系统还认它是默认助理，唤起后只说「此功能已关闭」；表未知时照常打开
                val mods by dev.yoli.pam.ui.ModuleStore.state.collectAsStateWithLifecycle()
                CompositionLocalProvider(LocalGraph provides g, LocalSnack provides snack, dev.yoli.pam.ui.LocalModules provides mods) {
                    // 应用锁开着并且需要验证：先验证再显示浮层，取消就关掉（app-lock §3.10）
                    val locked by dev.yoli.pam.AppLock.locked.collectAsStateWithLifecycle()
                    if (!locked && mods.isOff("default_assistant")) androidx.compose.foundation.layout.Box(androidx.compose.ui.Modifier.background(dev.yoli.pam.ui.Muse.bg).statusBarsPadding()) { dev.yoli.pam.ui.ModuleOffScreen(onBack = ::finish) }
                    else if (!locked) QuickChat(vm, onClosed = ::finish, onOpen = ::openChat)
                }
            }
        }
    }

    override fun onResume() {
        super.onResume()
        if (!dev.yoli.pam.AppLock.authenticating) dev.yoli.pam.AppLock.requireUnlock(this, onCancel = ::finish) {}
    }

    override fun onStop() {
        super.onStop()
        // 离开浮层即关闭（旋转等配置变更、应用锁正在输锁屏密码除外）
        if (!isChangingConfigurations && !dev.yoli.pam.AppLock.authenticating) finish()
    }

    override fun onDestroy() {
        super.onDestroy()
        if (!isChangingConfigurations) { FamiliarSession.finishCurrent(); Drafts.put(DRAFT_KEY, "") }
    }

    /** 打开浮层这次对话所在的会话（主要聊天或新开的旁聊），定位到最新一条 */
    private fun openChat(sessionId: String, messageId: String?) {
        // vivo 自由窗口下带 CLEAR_TOP 可能在系统侧崩，SafeStart 去掉 CLEAR_TOP 重试
        dev.yoli.pam.SafeStart.activity(this, Intent(this, MainActivity::class.java).apply {
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP)
            putExtra(Notifier.EXTRA_SESSION, sessionId)
            if (messageId != null) putExtra(Notifier.EXTRA_MESSAGE, messageId)
        })
        finish()
    }

    companion object { const val DRAFT_KEY = "quick" }
}

/** replyTo：助手回复在回哪条用户消息（delta.message_start 的 reply_to_message_id），用来认领只属于浮层的回复 */
data class QcMsg(val id: String, val mine: Boolean, val text: String, val streaming: Boolean = false, val hasCards: Boolean = false, val replyTo: String? = null) {
    val local get() = id.startsWith("local")
}

data class QcState(
    val messages: List<QcMsg> = emptyList(),
    val turnActive: Boolean = false,
    val error: String? = null,
    /** 发送失败后放回输入框的原文，回填后清空 */
    val retry: String? = null,
    /** 「旁聊中的对话」开着时：第一条发出后新旁聊的 id；为 null 时这次对话在主要聊天 */
    val sideSid: String? = null,
)

/** 只管这次打开浮层以后的往来：不加载历史。只认领回复浮层自己发出那几条用户消息的回复（reply_to_message_id），
 *  别的端、定时任务、主动推送同时进到同一会话的消息不显示。 */
class QuickChatModel : ViewModel() {
    private val g = App.graph
    private val _s = MutableStateFlow(QcState())
    val state: StateFlow<QcState> = _s
    /** 打开浮层时读一次开关；中途改设置不影响这次 */
    private val side = dev.yoli.pam.ui.DefaultAssistant.sideChat(g.app)
    private var mainSid = "main"
    private var seq = 0
    /** 认领的助手消息 id */
    private val mine = mutableSetOf<String>()
    /** 浮层发出且已 ack 的用户消息 id */
    private val sent = mutableSetOf<String>()
    /** 还没 ack 的发送数：期间先暂收带 reply_to 的回复，ack 后对不上的删掉 */
    private var pending = 0
    /** 上次发送失败的 (文字, client_message_id)：用户重发同一句时沿用，Core 已收下回执丢了的话不会多一条 */
    private var retryCmid: Pair<String, String>? = null
    /** 当前对话所在会话：主要聊天，或开关开着时第一条 ack 后的旁聊（之前为 null） */
    private val sid: String? get() = if (side) _s.value.sideSid else mainSid

    /** Core 已报过这一轮在忙（agent.status 非 idle）：之后回到 idle 就算这一轮结束，不靠 turn_done（Core 重启 / reset 时它不会来） */
    private var coreBusySeen = false
    /** 认领的回复的临时正文（stream.frame / stream.snapshot，CONTRACT「临时消息流 v2」） */
    private val stream = StreamV2()

    private fun requestSnapshot(session: String, message: String) {
        val request = java.util.UUID.randomUUID().toString()
        if (!stream.request(message, request)) return
        viewModelScope.launch {
            try {
                consumeStream(g.client.request("chat.stream.snapshot", jsonOf("session_id" to session, "message_id" to message, "request_id" to request)))
            } catch (e: RpcException) {
                stream.requestFailed(message, request)
                if (e.code in dev.yoli.pam.ui.ChatViewModel.STREAM_GONE) { stream.terminal(message); settleFromHistory(session, message) }
            }
        }
    }

    private fun consumeStream(p: JsonObject) {
        val mid = p.str("message_id") ?: return
        val request = p.str("request_id") ?: return
        if (!stream.acceptsSnapshot(mid, request)) return
        val id = StreamV2.Identity(p.str("epoch") ?: return, p.str("session_id") ?: return, p.str("turn_id") ?: return, mid, p.str("generation") ?: return)
        val result = if (p.str("type") == "stream.snapshot") {
            if (p.str("state") != "streaming") { stream.terminal(mid); settleFromHistory(id.session, mid); return }
            val channels = p.obj("channels")?.mapValues { (_, value) ->
                val channel = value as? JsonObject ?: return
                StreamV2.Channel(channel.str("text") ?: return, channel.long("end") ?: return)
            } ?: return
            stream.snapshot(id, request, channels)
        } else stream.append(id, p.str("channel") ?: return, p.long("start") ?: return, p.long("end") ?: return, p.str("text") ?: return)
        when (result) {
            StreamV2.Result.SNAPSHOT -> requestSnapshot(id.session, mid)
            StreamV2.Result.IGNORE -> Unit
            StreamV2.Result.APPLIED -> upsert(mid) { it.copy(text = stream.channels(mid)["text"]?.text.orEmpty()) }
        }
    }

    /** 消息已收口：临时正文作废，正文以持久历史为准 */
    private fun settleFromHistory(session: String, message: String) {
        viewModelScope.launch {
            val history = try { g.client.request("chat.history", jsonOf("session_id" to session, "limit" to 10)) } catch (_: RpcException) { return@launch }
            val persisted = history.objs("messages").firstOrNull { it.str("message_id") == message } ?: return@launch
            upsert(message) { it.copy(text = persisted.str("text").orEmpty(), streaming = false) }
        }
    }

    init {
        viewModelScope.launch { g.client.events.collect { onEvent(it.event, it.payload) } }
        // 工作状态以 Core 为准（S02）：hello_ok.status 快照与 agent.status 增量都落在 client.status
        viewModelScope.launch {
            g.client.status.collect { all ->
                if (!g.client.hasStatus || !_s.value.turnActive) return@collect
                val busy = all[targetSession()]?.busy == true
                if (busy) coreBusySeen = true
                else if (coreBusySeen && pending == 0) endTurn()
            }
        }
        // 重连：快照里这个会话不忙，而浮层还挂着这一轮 → 错过的 turn_done 不再让状态挂着（CS-06）
        viewModelScope.launch {
            var was = g.client.state.value is ConnState.Connected
            g.client.state.collect { st ->
                val c = st is ConnState.Connected
                if (c && !was && g.client.hasStatus && _s.value.turnActive && pending == 0 && g.client.status.value[targetSession()]?.busy != true) endTurn()
                was = c
            }
        }
    }

    private fun endTurn() {
        coreBusySeen = false
        _s.update { st -> st.copy(turnActive = false, messages = st.messages.map { it.copy(streaming = false) }) }
    }

    fun send(text: String) {
        val t = text.trim()
        if (t.isEmpty()) return
        // 只在客户端处理的命令：/stop 本地停；/side、/fork 浮层里开不了旁聊，不发给 Core（否则会当普通消息进主要聊天）
        if (t.lowercase() == "/stop") { stop(); return }
        val cmd = ChatLogic.isCommand(t)
        // 旁聊模式还没开出旁聊：斜杠命令不能开新旁聊（Core 回 bad_request），也不该落到主要聊天（如 /clear）
        if (ChatLogic.sideAsk(t) != null || ChatLogic.forkAsk(t) != null || (cmd && side && sid == null)) {
            _s.update { it.copy(error = tr(R.string.qc_cmd_main_only), retry = t) }
            return
        }
        // 斜杠命令同步返回，回复进行中也能发：不动 turnActive，免得把还在流的那一轮提前收掉
        val localId = "local${seq++}"
        if (!cmd && !_s.value.turnActive) coreBusySeen = false
        _s.update { it.copy(messages = it.messages + QcMsg(localId, true, t), turnActive = if (cmd) it.turnActive else true, error = null) }
        viewModelScope.launch {
            if (!CoreService.running) runCatching { CoreService.start(g.app) }
            g.client.start()
            val target = sid
            // 每次发送一个 client_message_id（Core 按它去重）：超时 / 断线后用户点重发同一句，沿用上次的编号，Core 已收下就不会多一条
            val cmid = ChatLogic.cmidFor(retryCmid, t)
            val params = when {
                !side -> jsonOf("text" to t, "client_message_id" to cmid)
                target == null -> jsonOf("text" to t, "side" to true, "client_message_id" to cmid)
                else -> jsonOf("text" to t, "session_id" to target, "client_message_id" to cmid)
            }
            if (!cmd) pending++
            runCatching { g.client.request("chat.stream", params, timeoutMs = 10_000, waitConnectedMs = 10_000) }
                .onSuccess { r ->
                    retryCmid = null
                    r.str("session_id")?.let { if (side) _s.update { st -> st.copy(sideSid = st.sideSid ?: it) } else mainSid = it }
                    val ack = r.str("message_id")
                    // ack 带回这条用户消息的 id：换掉本地 id，跳过去时能定位到刚发的这条
                    if (ack != null) {
                        sent += ack
                        _s.update { st -> st.copy(messages = st.messages.map { if (it.id == localId) it.copy(id = ack) else it }) }
                    } else r.str("text")?.let { out -> _s.update { it.copy(messages = it.messages + QcMsg("local${seq++}", false, out)) } }
                    if (!cmd) settle()
                }
                .onFailure { e ->
                    retryCmid = if (ChatLogic.keepCmid((e as? RpcException)?.code)) t to cmid else null
                    if (!cmd) settle()
                    val name = g.assistantName.value
                    val msg = when ((e as? RpcException)?.code) {
                        "offline", "timeout" -> tr(R.string.qc_err_offline, name)
                        "busy" -> tr(R.string.qc_err_busy, name)
                        "text_too_long" -> dev.yoli.pam.ui.ChatLogic.coreSaid("text_too_long", (e as RpcException).raw) ?: tr(R.string.cc_text_too_long)
                        else -> tr(R.string.qc_err_other)
                    }
                    _s.update { st ->
                        st.copy(messages = st.messages.filterNot { it.id == localId }, turnActive = if (cmd) st.turnActive else false, error = msg, retry = t)
                    }
                }
        }
    }

    fun stop() {
        val target = sid ?: return
        viewModelScope.launch { runCatching { g.client.request("chat.cancel", jsonOf("session_id" to target), timeoutMs = 10_000) } }
    }

    /** 一次发送有了结果：没有待 ack 的了，就删掉暂收的、回复的不是浮层消息的那些 */
    private fun settle() {
        pending = (pending - 1).coerceAtLeast(0)
        if (pending > 0) return
        val drop = _s.value.messages.filter { !it.mine && it.replyTo != null && it.replyTo !in sent }.map { it.id }.toSet()
        if (drop.isEmpty()) return
        mine -= drop
        _s.update { st -> st.copy(messages = st.messages.filterNot { it.id in drop }) }
    }

    fun clearError() = _s.update { it.copy(error = null) }

    fun retryTaken() = _s.update { it.copy(retry = null) }

    private fun onEvent(event: String, p: kotlinx.serialization.json.JsonObject) {
        val evSid = p.str("session_id")
        val mid = p.str("message_id")
        when (event) {
            "delta.message_start" -> {
                if (p.str("role") == "user" || mid == null) return
                // 只认领回复浮层消息的：定时任务、主动推送没有 reply_to_message_id；别的端那轮回的是别的用户消息
                val rt = p.str("reply_to_message_id") ?: return
                val ok = rt in sent || (pending > 0 && (sid == null || evSid == sid))
                if (!ok) return
                mine += mid
                upsert(mid) { it.copy(streaming = true, replyTo = rt) }
                if (evSid != null) {
                    stream.begin(mid)
                    requestSnapshot(evSid, mid)
                }
            }
            "stream.frame", "stream.snapshot" -> if (mid != null && mid in mine) consumeStream(p)
            "delta.message_patch" -> if (mid != null && mid in mine) p.str("text")?.let { full -> upsert(mid) { it.copy(text = full) } }
            "delta.presentation" -> {
                val host = p.str("host_message_id") ?: mid
                if (host != null && host in mine) upsert(host) { it.copy(hasCards = true) }
            }
            "delta.message_done" -> if (mid != null && mid in mine) {
                stream.terminal(mid)
                upsert(mid) { it.copy(streaming = false) }
                if (evSid != null) settleFromHistory(evSid, mid)
            }
            // 只收对话回合（origin=chat）的结束；定时任务结果、隐藏投递回合的 turn_done 不收掉浮层这一轮
            "delta.turn_done" -> if (_s.value.turnActive && evSid != null && evSid == sid && p.str("origin") == "chat") _s.update { st ->
                coreBusySeen = false
                // 走到这里 chat.stream 已 ack，用户消息已进会话，坏的是回复：不能提示「没发出去」，免得用户重发（自定文案）
                st.copy(turnActive = false, messages = st.messages.map { it.copy(streaming = false) },
                    error = if (p.str("status") == "error") tr(if (st.sideSid != null) R.string.qc_err_reply_side else R.string.qc_err_reply) else st.error)
            }
        }
    }

    private fun upsert(mid: String, f: (QcMsg) -> QcMsg) = _s.update { st ->
        val i = st.messages.indexOfFirst { it.id == mid }
        if (i >= 0) st.copy(messages = st.messages.toMutableList().also { it[i] = f(it[i]) })
        else st.copy(messages = st.messages + f(QcMsg(mid, false, "", streaming = true)))
    }

    /** 跳过去时定位的那一条：最新一条已有 Core id 的消息（斜杠命令结果不入库，没有 id） */
    fun lastMessageId(): String? = _s.value.messages.lastOrNull { !it.local }?.id

    /** 头部按钮 / 「在…中查看」去的会话：开出旁聊后是那条旁聊，否则主要聊天 */
    fun targetSession(): String = _s.value.sideSid ?: mainSid
}

@Composable
private fun QuickChat(vm: QuickChatModel, onClosed: () -> Unit, onOpen: (String, String?) -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val s by vm.state.collectAsStateWithLifecycle()
    val conn by g.client.state.collectAsStateWithLifecycle()
    // 「努力工作中」和停止钮只跟浮层自己发出的那一轮（§3.11）：别的端、定时任务的回复浮层里看不到，不显示也不让停
    // 本轮进行中再看 agent.status 区分「等你确认」；首个状态到达前按 working。Core 报过忙又回到 idle 时 model 收掉 turnActive（不再回落成 working）
    val agent by g.client.status.collectAsStateWithLifecycle()
    val activity = if (!s.turnActive) "idle" else agent[vm.targetSession()]?.activity?.takeIf { it != "idle" } ?: "working"
    val busy = activity != "idle"
    val shown = remember { MutableTransitionState(false).apply { targetState = true } }
    fun close() { shown.targetState = false }
    // 退场动画放完再 finish；减弱动效时 motion() 为 snap，立即结束
    LaunchedEffect(shown.currentState, shown.targetState) { if (!shown.targetState && !shown.currentState && shown.isIdle) onClosed() }
    BackHandler { close() }

    val density = LocalDensity.current
    val drag = remember { Animatable(0f) }
    val scope = rememberCoroutineScope()
    val dismissPx = with(density) { 120.dp.toPx() }
    val back = motion<Float>(200)
    // 下滑关闭只挂在头部：对话区滚动、输入框拖选不会被当成关闭
    val dragHeader = Modifier.draggable(
        rememberDraggableState { d -> scope.launch { drag.snapTo((drag.value + d).coerceAtLeast(0f)) } },
        Orientation.Vertical,
        onDragStopped = { if (drag.value > dismissPx) close() else drag.animateTo(0f, back) },
    )

    Box(Modifier.fillMaxSize()) {
        AnimatedVisibility(shown, enter = fadeIn(motion(300)), exit = fadeOut(motion(300))) {
            Box(
                Modifier.fillMaxSize().background(Color.Black.copy(alpha = 0.32f))
                    .clickable(remember { MutableInteractionSource() }, indication = null, onClickLabel = tr(R.string.qc_close)) { close() }
                    .semantics { contentDescription = tr(R.string.qc_close) },
            )
        }
        AnimatedVisibility(
            shown, Modifier.align(Alignment.BottomCenter),
            enter = slideInVertically(motion(300)) { it }, exit = slideOutVertically(motion(300)) { it },
        ) {
            Column(
                Modifier.widthIn(max = 600.dp).fillMaxWidth()
                    .offset { IntOffset(0, drag.value.roundToInt()) }
                    .clip(RoundedCornerShape(topStart = 28.dp, topEnd = 28.dp))
                    .background(Muse.surface)
                    .clickable(remember { MutableInteractionSource() }, indication = null) {}
                    .navigationBarsPadding().imePadding()
                    .padding(bottom = 6.dp),
            ) {
                val inSide = s.sideSid != null
                val openIt = { onOpen(vm.targetSession(), vm.lastMessageId()) }
                Header(conn, activity, dragHeader, inSide, openIt)
                if (s.messages.isNotEmpty()) Messages(s.messages, inSide, openIt, Modifier.weight(1f, fill = false))
                s.error?.let {
                    Text(it, style = MuseType.caption.copy(color = Muse.destructive), modifier = Modifier.padding(horizontal = 20.dp, vertical = 4.dp))
                }
                Composer(
                    draftKey = QuickChatActivity.DRAFT_KEY, turnActive = busy, isMain = true, quote = null,
                    onClearQuote = {}, onSend = { t, _ -> vm.send(t) }, onStop = vm::stop,
                    onTyping = { if (s.error != null) vm.clearError() },
                    prefill = s.retry, onPrefillTaken = vm::retryTaken,
                    showAttach = false, autoFocus = true,
                    showMic = false, hiddenCmds = setOf("/side", "/fork"),
                )
            }
        }
        SnackbarHost(snack.host, Modifier.align(Alignment.TopCenter).statusBarsPadding().padding(12.dp)) { d ->
            Snackbar(d, shape = RoundedCornerShape(16.dp), containerColor = Muse.text, contentColor = Muse.bg, actionColor = Muse.accentSoft)
        }
    }
}

@Composable
private fun Header(conn: ConnState, activity: String, dragModifier: Modifier, inSide: Boolean, onOpenChat: () -> Unit) {
    // 这一页没有横幅：第二行用横幅同一组文案（chat-status §12）——正在连接… / 正在重新连接… / 暂时连不上 Familiar，正在重试。/ 没联网；连上后才看工作状态
    val ctx = LocalContext.current
    val up = conn is ConnState.Connected
    var since by remember { mutableLongStateOf(System.currentTimeMillis()) }
    var tick by remember { mutableIntStateOf(0) }
    var everUp by remember { mutableStateOf(up) }
    LaunchedEffect(up) {
        if (up) { everUp = true; return@LaunchedEffect }
        since = System.currentTimeMillis()
        while (true) { delay(1000); tick++ }
    }
    val online = remember(tick, up) {
        val cm = ctx.getSystemService(ConnectivityManager::class.java)
        cm?.activeNetwork?.let { cm.getNetworkCapabilities(it)?.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET) } == true
    }
    val status = (if (up) null else { tick; connStatusText(conn, System.currentTimeMillis() - since, everUp, online) }) ?: when {
        activity == "needs_approval" -> tr(R.string.waiting_for_you)
        activity != "idle" -> tr(R.string.working_hard)
        else -> null
    }
    Column(Modifier.fillMaxWidth().then(dragModifier).padding(start = 20.dp, end = 8.dp, top = 14.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            MuseAvatar(24)
            Text(assistantName(), style = MuseType.cardTitle, modifier = Modifier.padding(start = 8.dp).weight(1f))
            IconButton(onOpenChat) { Icon(FamiliarIcons.ext, tr(if (inSide) R.string.qc_open_side else R.string.qc_open_main), tint = Muse.textSecondary) }
        }
        if (status != null) Text(status, style = MuseType.caption, modifier = Modifier.padding(bottom = 4.dp))
    }
}

@Composable
private fun Messages(list: List<QcMsg>, inSide: Boolean, onViewInChat: () -> Unit, modifier: Modifier) {
    val maxH = (LocalConfiguration.current.screenHeightDp / 2).dp
    val ls = rememberLazyListState()
    val tail = list.lastOrNull()
    LaunchedEffect(list.size, tail?.text?.length) { if (list.isNotEmpty()) ls.scrollToItem(list.lastIndex, Int.MAX_VALUE / 2) }
    // 播报（同主聊天 E32）：一条回复写完后完整读一次，流式期间不读碎片
    val view = LocalView.current
    val streamed = remember { HashSet<String>() }
    val name = assistantName()
    LaunchedEffect(list) {
        for (m in list) {
            if (m.mine) continue
            if (m.streaming) streamed += m.id
            else if (streamed.remove(m.id) && m.text.isNotBlank()) view.announceForAccessibility(tr(R.string.muse_prefix, name) + Md.plain(m.text))
        }
    }
    LazyColumn(
        modifier.fillMaxWidth().heightIn(max = maxH), state = ls,
        contentPadding = androidx.compose.foundation.layout.PaddingValues(horizontal = ChatGutter, vertical = 8.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        items(list, key = { it.id }) { m ->
            if (m.mine) Box(Modifier.fillMaxWidth(), contentAlignment = Alignment.CenterEnd) {
                Text(
                    m.text, style = MuseType.body.copy(color = Muse.userText),
                    modifier = Modifier.widthIn(max = 300.dp).clip(RoundedCornerShape(20.dp)).background(Muse.userBubble).padding(horizontal = 14.dp, vertical = 9.dp),
                )
            } else Column(Modifier.fillMaxWidth()) {
                // 只有卡片没有正文：不画空气泡，只留「在主要聊天中查看 ›」
                if (m.text.isNotBlank() || m.streaming) Box(Modifier.clip(RoundedCornerShape(20.dp)).background(Muse.agentBubble).padding(horizontal = 14.dp, vertical = 9.dp)) {
                    MarkdownText(m.text, style = MuseType.body, cursorAlpha = if (m.streaming) 1f else null)
                }
                if (m.hasCards) Text(
                    tr(if (inSide) R.string.qc_view_in_side else R.string.qc_view_in_main), style = MuseType.caption.copy(color = Muse.accent),
                    modifier = Modifier.padding(start = 6.dp, top = 4.dp).clickable(onClick = onViewInChat),
                )
            }
        }
    }
}

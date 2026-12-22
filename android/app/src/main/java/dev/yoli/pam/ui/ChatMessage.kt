// 单条消息：定时任务标记、工具运行中的一行活动提示（不显示工具名和 JSON，结束即消失）、气泡（markdown、流式闪烁光标、
// 组内圆角、高亮渐隐）、引用块、心情徽标、长按浮层（心情 / 回复 / 复制 / 删除，见 MessageActions.kt），同样的动作挂到 TalkBack 自定义操作上。
package dev.yoli.pam.ui

import androidx.compose.ui.draw.drawBehind

import dev.yoli.pam.R
import dev.yoli.pam.tr

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.os.Build
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.keyframes
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.TileMode
import androidx.compose.ui.graphics.Brush
import androidx.compose.animation.core.LinearEasing
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.CustomAccessibilityAction
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.customActions
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.unit.dp
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.layout.positionOnScreen
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.toSize
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.gestures.detectHorizontalDragGestures
import androidx.compose.ui.input.pointer.pointerInput
import kotlinx.coroutines.launch
import dev.yoli.pam.proto.str

/** 消息里的卡片 / 图片：连续的图片（image 卡、viewer=image 的文件卡）并成一个网格（chat-messages E21） */
private sealed interface Piece {
    data class Card(val p: Presentation) : Piece
    data class Images(val list: List<ChatImage>, val caption: String?, val key: String, val pids: List<String> = listOf(key)) : Piece
    /** 这条消息里有能原地播的视频：其余文件卡折成一行「过程文件 N 个」，排在最后一个视频后面 */
    data class Fold(val items: List<Presentation>, val count: Int, val key: String) : Piece
}
private fun piecesOf(all: List<Presentation>): List<Piece> {
    val out = mutableListOf<Piece>()
    val (ps, fold) = InlineVideoLogic.splitProcess(all)
    val lastVideo = if (fold.isEmpty()) null else ps.lastOrNull(InlineVideoLogic::isVideoCard)
    // 选项卡始终在最底（cards-widgets §2.5、Muse F3）：直播时后到的文件卡 / 简报卡也不能排到它下面
    for (p in ps.filter { it.kind != "option" } + ps.filter { it.kind == "option" }) {
        val img = if (p.kind == "image") (p.data["images"] as? kotlinx.serialization.json.JsonArray).orEmpty().mapNotNull { (it as? kotlinx.serialization.json.JsonObject)?.let(ChatImage::of) }
            else if (p.kind == "file") listOfNotNull(ChatImage.ofFile(p.data)).ifEmpty { null } else null
        val prev = out.lastOrNull()
        when {
            img == null -> out += Piece.Card(p)
            p.kind == "file" && prev is Piece.Images && prev.caption == null -> out[out.lastIndex] = prev.copy(list = prev.list + img, pids = prev.pids + p.id)
            else -> out += Piece.Images(img, if (p.kind == "image") p.data.str("caption") else null, p.id)
        }
        if (p === lastVideo) out += Piece.Fold(fold, InlineVideoLogic.foldCount(fold), fold.first().id)
    }
    return out
}

/** 气泡 / 卡片 / 图片的最大宽（屏宽的比例）：只在这里定义（D-15），web 是 styles.css --bubble-max */
const val BUBBLE_MAX = 0.88f

/** 分组角帽（E06）：作者一侧贴邻的角收小到 6；joinTop / joinBottom = 上 / 下还有同组条目。
 *  默认超椭圆（chat-messages E04，同 web .bubble / .pcard.sq 的 corner-shape: squircle）：文字气泡、卡片、文件卡；
 *  round = true 用普通圆弧，只给图片块（同 web .img-grid 只有 border-radius） */
fun groupShape(user: Boolean, joinTop: Boolean, joinBottom: Boolean, big: androidx.compose.ui.unit.Dp = 22.dp, round: Boolean = false): androidx.compose.ui.graphics.Shape {
    val small = 6.dp
    val a = if (joinTop) small else big; val b = if (joinBottom) small else big
    return when {
        round && user -> RoundedCornerShape(big, a, b, big)
        round -> RoundedCornerShape(a, big, big, b)
        user -> SquircleShape(big, a, b, big)
        else -> SquircleShape(a, big, big, b)
    }
}

@Composable
fun MessageItem(
    m: ChatMsg, prevSame: Boolean, nextSame: Boolean, highlighted: Boolean, vm: ChatViewModel,
    flashing: Boolean = false,
    prev: ChatMsg? = null,
    onOpenArtifact: (String) -> Unit, onOpenSession: (String) -> Unit,
    onOpenTask: (ChatMsg) -> Unit = {},
    timeLabel: String? = null,
    trace: List<TraceItem>? = null, // 这条回复前面这一段的思考和步骤（ChatTrace.byShown）
    traceLive: Boolean = false, // 进行中优先显示当前动作
    status: String? = null, // 最上面的实时状态行（只给最后那条在做的回复）
    phones: List<ToolCall> = emptyList(), // 这条消息里要画手机任务卡的那几次 phone.use（PhoneCards.toolsOf）
    collapseOptions: Boolean = false,
    /** 交互开关：3 步导览把真实气泡喂预制消息时置 false —— 长按菜单 / 滑动回复 / 双击心情 / 选中 / 删除全部关掉，
     *  只留外观（照 Web 侧演示态 locked 同口径：镜像真实组件，但不让演示数据接上真实动作） */
    interactive: Boolean = true,
) {
    val user = m.role == "user"
    // 点引用条跳回（RU-Q4，Muse B13）与定位高亮（E30）同一个效果：整条闪一次共 2 秒，0–10% 亮起、10%–60% 保持、之后淡出，圆角 12，不加文字；与 web .msg.reply-hl 同（react-ui D-21）
    val flash = remember { androidx.compose.animation.core.Animatable(0f) }
    val reduce = LocalReduceMotion.current
    val lit = flashing || highlighted
    androidx.compose.runtime.LaunchedEffect(lit) {
        if (!lit) return@LaunchedEffect
        if (reduce) { flash.snapTo(1f); kotlinx.coroutines.delay(2000); flash.snapTo(0f); return@LaunchedEffect }
        flash.snapTo(0f); flash.animateTo(1f, tween(200)); kotlinx.coroutines.delay(1000); flash.animateTo(0f, tween(800))
    }
    val badge = if (user) m.assistantReaction else m.userReaction
    val badgeView: (@Composable androidx.compose.foundation.layout.BoxScope.() -> Unit)? = if (badge == null) null else {
        { ReactionBadge(badge, interactive = !user, live = m.reactLive, tone = if (user) m.assistantTone else m.userTone, modifier = Modifier.align(Alignment.BottomEnd).offset(x = (-4).dp, y = 20.dp), onRemove = { vm.react(m, null) }) }
    }
    // 时间分隔（E22）：居中一行 caption、tertiary，上 16 下 8；打断分组（用户 10-31 定 U-03：保持居中）
    if (timeLabel != null) Text(
        timeLabel, style = MuseType.caption, textAlign = androidx.compose.ui.text.style.TextAlign.Center,
        modifier = Modifier.fillMaxWidth().padding(top = 16.dp, bottom = 0.dp),
    )
    Column(
        Modifier.fillMaxWidth().padding(top = if (prevSame) 4.dp else if (timeLabel != null) 8.dp else 12.dp)
            // 高亮底色四周外扩 6dp、圆角 12（与 web box-shadow 同）；只画不裁切，审批卡阴影和往下挂的徽标不会被切掉
            .drawBehind {
                if (flash.value > 0f) {
                    val o = 6.dp.toPx()
                    drawRoundRect(Muse.accent.copy(alpha = 0.12f * flash.value), topLeft = androidx.compose.ui.geometry.Offset(-o, -o),
                        size = androidx.compose.ui.geometry.Size(size.width + 2 * o, size.height + 2 * o), cornerRadius = androidx.compose.ui.geometry.CornerRadius(12.dp.toPx()))
                }
            }
            .padding(bottom = if (badge != null) 20.dp else 0.dp), // 心情徽标往下挂 20dp（Muse mb-5）；挂在最后一项上，不压下一项
        horizontalAlignment = if (user) Alignment.End else Alignment.Start,
    ) {
        // 定时任务结果：同一次运行连着几条只在第一条上方标一次（tasks-tracking D3/D6）
        // Familiar 自己发起的（目标推进的话、主动卡、定时任务 / 跟进 / 提醒的结果）：顶上的标签，点了去那个目标 / 任务（目标模块关着时只标不跳）。
        // 旧 Core 不给 label：定时任务结果照旧画小标签，同一次运行连着几条只在第一条上方标一次（tasks-tracking D3/D6）
        val modules = LocalModules.current
        val cards = remember(m.presentations, modules) {
            ChatLogic.contentCards(m.presentations).filterNot { modules.cardOff(it.kind) }
        }
        val label = m.label?.takeIf { !user }
        if (label != null) {
            val nav = LocalOpenNav.current
            val open: (() -> Unit)? = if (LocalModules.current.isOff("goals")) null else when (label.openType) {
                "goal" -> label.openId?.let { id -> { nav("goal", id, null) } }
                "task" -> if (m.taskId != null) ({ onOpenTask(m) }) else label.openId?.let { id -> { nav("task", id, label.openRun) } }
                "goals" -> ({ nav("goals", "", null) })
                "discovery" -> if (LocalModules.current.isOff("proactive")) null else ({
                    val card = cards.firstOrNull { it.kind == "proactive_card" }
                    val exit = card?.let { DiscoveryLogic.cardItems(it.data).singleOrNull()?.str("exit") }
                    nav("discovery", exit.orEmpty(), null)
                })
                else -> null
            }
            // 链上的一层：归出来的大事去目标页那一组，任务挂着的目标去那个目标
            val up: ((Int) -> (() -> Unit)?)? = if (LocalModules.current.isOff("goals")) null else { i ->
                label.chain.getOrNull(i)?.let { n ->
                    val gid = n.goalId
                    when { gid != null -> ({ nav("goal", gid, null) }); n.nodeId != null -> ({ nav("group", ChatLogic.groupKey(label.chain, i), null) }); else -> null }
                }
            }
            val shown = remember(label, cards) { DiscoveryLogic.messageLabel(label, cards) }
            MsgLabelRow(shown, open, up)
        } else if (!user && m.taskId != null && !(prev?.taskId == m.taskId && prev?.runId == m.runId)) TaskLabel { onOpenTask(m) }
        // 思考和过程（design-trace）：在回复正文上面
        if (!user && (!trace.isNullOrEmpty() || status != null)) TraceProcess(trace.orEmpty(), traceLive, status, m.status, m.id)
        val q = m.shownQuote
        // 可见条目：气泡、卡片、图片都算组内条目，按序收角（E06 E20）
        val hasBody = m.body.isNotBlank()
        // 极短屏打字时避免末条快捷回复独占视口。只收起绘制项，保留原消息的长按权限与卡片状态。
        val hideChoices = collapseOptions && hasBody && m.role == "assistant" && phones.isEmpty() &&
            cards.all { it.kind == "option" && !ChatLogic.showsFreeInput(it) && it.data["phone"] == null }
        val pieces = remember(cards, hideChoices) { if (hideChoices) emptyList() else piecesOf(cards) }
        // 徽标挂在这条消息的最后一项上（正文后跟卡片 / 图片时挂最后那张）；只有附件的用户消息挂在附件上
        // 用户附件在文字上方，也算组内一项（E06）
        val hasAtts = user && m.attachments.isNotEmpty()
        // 引用块：这条有引用就画，不论这条自己是正文、卡片还是只有附件（B12 的「没有正文不显示」指被引的那条；web 同）
        if (q != null && (hasBody || pieces.isNotEmpty() || hasAtts)) ReplyContext(m.role, q, vm::jumpTo)
        val n = (if (hasAtts) 1 else 0) + (if (hasBody) 1 else 0) + pieces.size
        var k = 0
        fun joins(): Pair<Boolean, Boolean> { val i = k++; return ((i == 0 && prevSame && q == null) || i > 0) to (nextSame || i < n - 1) }
        if (hasAtts) {
            val (t, b) = joins()
            // 只发了附件的消息也能长按 回复 / 删除（CONTRACT：可被 reply_to、可删）；用户消息没有心情入口（RU-M3）
            PieceActions(m, vm, Corners.group(true, t, b, 16f), quoteText = if (hasBody) m.body else ChatLogic.attachmentsPreview(m.attachments), canDelete = ChatLogic.canDelete(m)) { mod, _ ->
                Box { UserAttachments(m.attachments, t, b, modifier = mod); if (!hasBody && pieces.isEmpty()) badgeView?.invoke(this) }
            }
        }
        if (hasBody) { val (t, b) = joins(); Bubble(m, user, t, b, vm, badge = if (pieces.isEmpty()) badgeView else null, interactive = interactive) }
        phones.forEach { t ->
            Spacer(Modifier.height(4.dp))
            // 手机任务卡也套统一外壳：⋯ 里的项取 Core 的 menu（任务结束了才有删除）；老 Core 没有 menu = 没有项（旧规则本来没有菜单）
            CardFrame(CardMenuLogic.resolve(t.phone!!.menu) { emptyList() }, onGone = vm::dropAfterGone) { PhoneCardView(t.phone, vm) }
        }
        if (!user && !m.streaming && m.status == "interrupted") Text(tr(R.string.stopped), style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.padding(start = 6.dp, top = 4.dp))
        if (!user && !m.streaming && m.status == "failed") {
            if (m.failReason != null) Column(Modifier.padding(start = 6.dp, top = 4.dp)) {
                Text(m.failReason, style = MuseType.caption, color = Muse.textSecondary)
                if (m.paidAsk != null) PaidAskRow(m.paidAsk, vm) { vm.retryAfter(m) }
                else Text(tr(R.string.retry), style = MuseType.caption.copy(color = Muse.link),
                    modifier = Modifier.clickable(onClickLabel = tr(R.string.retry)) { vm.retryAfter(m) }.padding(vertical = 4.dp))
                FailDetail(m.failDetail)
            } else Text(
                tr(R.string.reply_unfinished_retry), style = MuseType.caption.copy(color = Muse.link),
                modifier = Modifier.padding(start = 2.dp, top = 0.dp).clickable(onClickLabel = tr(R.string.retry)) { vm.retryAfter(m) }.padding(4.dp),
            )
        }
        if (user && m.failed && (m.noResend || m.sendError == tr(R.string.cm_busy))) Text(
            m.sendError ?: tr(R.string.cc_failed), style = MuseType.caption.copy(color = Muse.destructive), modifier = Modifier.padding(top = 0.dp, end = 2.dp).padding(4.dp),
        ) else if (user && m.failed) Text(
            (m.sendError ?: tr(R.string.cc_failed)) + " · " + tr(R.string.resend), style = MuseType.caption.copy(color = Muse.destructive),
            modifier = Modifier.padding(top = 0.dp, end = 2.dp).clickable(onClickLabel = tr(R.string.resend)) { vm.resend(m) }.padding(4.dp),
        ) else if (user && SteerLogic.note(m.steer) != null) Text(
            tr(SteerLogic.note(m.steer)!!), style = MuseType.caption.copy(color = Muse.textTertiary), modifier = Modifier.padding(top = 0.dp, end = 2.dp).padding(4.dp),
        )
        pieces.forEachIndexed { i, pc ->
            val (t, b) = joins()
            val tail = if (i == pieces.lastIndex) badgeView else null
            Spacer(Modifier.height(4.dp))
            when (pc) {
                is Piece.Card -> Box {
                    PresentationCard(pc.p, vm, onOpenArtifact, onOpenSession, host = m, shape = groupShape(user, t, b, 16.dp, round = true), corners = Corners.group(user, t, b, 16f, round = true))
                    tail?.invoke(this)
                }
                is Piece.Fold -> Box { ProcessFold(pc.items, pc.count, pc.key, vm, onOpenArtifact, onOpenSession, m, groupShape(user, t, b, 24.dp)) }
                is Piece.Images -> BoxWithConstraints(Modifier.fillMaxWidth(), contentAlignment = if (user) Alignment.CenterEnd else Alignment.CenterStart) {
                    val w = maxWidth * BUBBLE_MAX
                    // 图片也能长按点心情 / 回复（只有图片的 Familiar 消息，RU-W1-5）：回复发这张图卡的 presentation_id，引用条写说明文字，没有就写「图片」
                    PieceActions(m, vm, Corners.group(user, t, b, 16f, round = true), quoteText = pc.caption?.takeIf { it.isNotBlank() } ?: tr(R.string.image_generic),
                        quoteId = pc.key.takeIf { it.startsWith("wgt_") }, cards = pc.pids.takeIf { ChatLogic.canDeleteCard(m, "image", pc.pids.firstOrNull()) }) { mod, _ ->
                        Box(mod) { ImageGrid(pc.list, pc.caption, shape = groupShape(user, t, b, 16.dp, round = true), modifier = Modifier.widthIn(max = w)); tail?.invoke(this) }
                    }
                }
            }
        }
        // 后台任务被拦在付费来源前发到主会话的那条提示（meta.paid_ask）：同样给「换 / 不换」，换了不重试（后台任务下次照新选择走）
        if (!user && m.status != "failed" && m.paidAsk != null) Box(Modifier.padding(start = 6.dp, top = 4.dp)) { PaidAskRow(m.paidAsk, vm, null) }
        if (!user && m.sourceFix.isNotEmpty()) Box(Modifier.padding(start = 6.dp, top = 4.dp)) { SourceFixRow(m.sourceFix) }
        // 回复下面不标来源（用户 11-11：多余）；只有这条没用上本该用的来源时说一句（Core 的 instead_of，同 web .msg-fallback）。用了哪个来源在长按菜单里看
        val alt = m.modelSource?.let { ModelSourceLogic.fallbackNote(it, { n, u -> tr(R.string.mdl_share_skipped_fmt, n, u) }, tr(R.string.mdl_platform)) }
        if (!user && !m.streaming && !nextSame && alt != null) Text(alt, style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.padding(start = 6.dp, top = 4.dp))
    }
}

/** 输入来源断了、Core 修不好时那条提示下的「去修复」：直达系统设置（通知使用权 / 本 App 权限页） */
@Composable
internal fun SourceFixRow(fixes: List<String>) {
    val ctx = androidx.compose.ui.platform.LocalContext.current
    Row(horizontalArrangement = Arrangement.spacedBy(16.dp)) {
        for (f in fixes) Text(tr(if (f == SourceFix.NOTIF) R.string.src_fix_notif else R.string.src_fix_perm), style = MuseType.caption.copy(color = Muse.link),
            modifier = Modifier.clickable { if (f == SourceFix.NOTIF) SysPerms.openNotifAccess(ctx) else SysPerms.openAppDetails(ctx) }.padding(vertical = 4.dp))
    }
}

/** 主力不可用、被拦在付费来源前（CONTRACT 付费来源闸门）：「换成 X」记住 allow 并重试，「不换」记住 never；选一次就记住，设置 › 模型里能改 */
@Composable
internal fun PaidAskRow(ask: PaidAsk, vm: ChatViewModel, retry: (() -> Unit)?) {
    val snack = LocalSnack.current
    val scope = androidx.compose.runtime.rememberCoroutineScope()
    var answered by remember(ask) { mutableStateOf(false) }
    if (answered) return
    Row(horizontalArrangement = Arrangement.spacedBy(16.dp)) {
        Text(tr(R.string.mdl_paid_switch_fmt, ask.sourceName), style = MuseType.caption.copy(color = Muse.link),
            modifier = Modifier.clickable { scope.launch {
                if (vm.answerPaid("allow", retry)) answered = true else snack.show(tr(R.string.mdl_paid_save_failed))
            } }.padding(vertical = 4.dp))
        Text(tr(R.string.mdl_paid_keep), style = MuseType.caption.copy(color = Muse.link),
            modifier = Modifier.clickable { scope.launch {
                if (vm.answerPaid("never")) { answered = true; snack.show(tr(R.string.mdl_paid_kept)) } else snack.show(tr(R.string.mdl_paid_save_failed))
            } }.padding(vertical = 4.dp))
    }
}

/** 气泡 + 长按浮层（RU-A1）+ 心情徽标（RU-E4 RU-E5）。操作只有 心情 / 回复 / 复制 / 删除（Familiar 的）、回复 / 复制 / 删除（用户的） */
@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun Bubble(
    m: ChatMsg, user: Boolean, joinTop: Boolean, joinBottom: Boolean, vm: ChatViewModel,
    badge: (@Composable androidx.compose.foundation.layout.BoxScope.() -> Unit)? = null,
    interactive: Boolean = true,
) {
    val ctx = LocalContext.current
    val snack = LocalSnack.current
    val haptic = LocalHapticFeedback.current
    val density = LocalDensity.current
    val viewport = LocalChatViewport.current
    val name = assistantName()
    val shape = groupShape(user, joinTop, joinBottom, 16.dp, round = true)

    var bounds by remember { mutableStateOf<Rect?>(null) }
    var press by remember { mutableStateOf<PressFrame?>(null) }
    var picker by remember { mutableStateOf(false) }
    val canReact = interactive && !user && !m.streaming && m.stable && Reactions.on
    val canReply = interactive && !m.streaming && m.stable
    val canCopy = interactive && !m.streaming && !m.failed && m.body.isNotBlank() // 发送失败的本地消息不出菜单（RU-W1-5）
    val canDelete = interactive && ChatLogic.canDelete(m)
    var confirmDelete by remember { mutableStateOf(false) }
    // 「这类事以后不用管」只在长按菜单里（不放卡 / 选项上）：Familiar 自己发起的消息才有，Core 在 label.mute 给文字
    val g = LocalGraph.current
    var muted by remember(m.id, m.label?.muted) { mutableStateOf(m.label?.muted == true) }
    val muteLabel = m.label?.mute?.takeIf { !user && !m.streaming }
    var selecting by remember { mutableStateOf(false) }
    var expanded by remember(m.id) { mutableStateOf(false) }
    val canSelect = interactive && !m.streaming && m.body.isNotBlank() // 选择文本（Muse 移动端 Select）：可以只选一部分
    val selectText = if (user) m.body else Reactions.copyPlain(m.body)
    val mine = m.userReaction
    val copy = {
        // Familiar 的去 markdown 记号（列表写「• 」）；用户的复制原文。Android 13 起系统自己提示，只在更早的版本弹 snackbar
        val ok = runCatching { copyText(ctx, if (user) m.body else Reactions.copyPlain(m.body)) }.isSuccess
        if (!ok) snack.show(tr(R.string.copy_failed)) else if (Build.VERSION.SDK_INT < 33) snack.show(tr(R.string.copied))
    }
    // 「复制」给去掉记号的纯文字；带 markdown 记号的 Familiar 消息另给「复制 Markdown」拿原文
    val hasMarks = remember(m.body, user) { !user && Reactions.copyPlain(m.body) != Reactions.copyMarkdown(m.body) }
    val canCopyMd = canCopy && hasMarks
    val external = remember(user, m.body) { if (user) splitExternal(m.body).takeIf { parts -> parts.any { it.label != null } } else null }
    val copyMd = {
        val ok = runCatching { copyText(ctx, Reactions.copyMarkdown(m.body)) }.isSuccess
        if (!ok) snack.show(tr(R.string.copy_failed)) else if (Build.VERSION.SDK_INT < 33) snack.show(tr(R.string.copied))
    }
    val reply = { vm.setQuote(m) }
    val react = { e: String -> vm.react(m, Reactions.next(mine, e)) }
    val actions = buildList {
        if (canReact) add(CustomAccessibilityAction(tr(R.string.react)) { picker = true; true })
        if (canReact && mine != null) add(CustomAccessibilityAction(tr(R.string.remove_reaction, mine)) { vm.react(m, null); true })
        if (canReply) add(CustomAccessibilityAction(tr(R.string.reply)) { reply(); true })
        if (canCopy) add(CustomAccessibilityAction(tr(R.string.copy)) { copy(); true })
        if (canCopyMd) add(CustomAccessibilityAction(tr(R.string.copy_markdown)) { copyMd(); true })
        if (canSelect) add(CustomAccessibilityAction(tr(R.string.select_text)) { selecting = true; true })
        if (canDelete) add(CustomAccessibilityAction(tr(R.string.delete)) { confirmDelete = true; true })
    }
    val cursor = if (m.streaming && !user) blinkingCursor() else null

    // 滑动即回复（Muse 移动端：手机上滑动消息即回复）：气泡向右拖过 56dp 松手就回复，最多跟手 72dp，过线震一下；松手弹回。
    // 方向自定（两侧都向右，同常见 IM）；拖动超过触摸阈值才算，竖向滚动和长按不受影响
    val swipe = remember { androidx.compose.animation.core.Animatable(0f) }
    val scope = androidx.compose.runtime.rememberCoroutineScope()
    val trigger = with(density) { 56.dp.toPx() }
    val maxSwipe = with(density) { 72.dp.toPx() }
    var armed by remember { mutableStateOf(false) }
    // pointerInput 的闭包只在 key 变时重建：reply 随消息 / 选中状态变，用 rememberUpdatedState 取最新，别回复到旧值
    val replyNow by androidx.compose.runtime.rememberUpdatedState(reply)
    val swipeMod = if (!canReply) Modifier else Modifier.pointerInput(m.id) {
        detectHorizontalDragGestures(
            onDragEnd = { if (armed) replyNow(); armed = false; scope.launch { swipe.animateTo(0f, tween(MuseDuration.fast)) } },
            onDragCancel = { armed = false; scope.launch { swipe.animateTo(0f, tween(MuseDuration.fast)) } },
        ) { ch, dx ->
            val v = (swipe.value + dx).coerceIn(0f, maxSwipe)
            if (v != swipe.value) ch.consume()
            val now = v >= trigger
            if (now && !armed) haptic.performHapticFeedback(HapticFeedbackType.LongPress)
            armed = now
            scope.launch { swipe.snapTo(v) }
        }
    }
    BoxWithConstraints(Modifier.fillMaxWidth().then(swipeMod), contentAlignment = if (user) Alignment.CenterEnd else Alignment.CenterStart) {
        val maxW = maxWidth * BUBBLE_MAX
        val when_ = remember(m.createdAt) { Reactions.menuTime(m.createdAt) }
        if (swipe.value > 0f) Icon(FamiliarIcons.reply, null, Modifier.align(Alignment.CenterStart).padding(start = 4.dp).size(20.dp).graphicsLayer { alpha = (swipe.value / trigger).coerceIn(0f, 1f) }, tint = Muse.textSecondary)
        Box(Modifier.graphicsLayer { translationX = swipe.value }) {
            val bubbleMod = Modifier.widthIn(max = maxW)
                    .onGloballyPositioned { c ->
                        val r = Rect(c.positionOnScreen(), c.size.toSize())
                        val old = bounds; bounds = r
                        // 浮层开着时气泡挪动（滚动、新消息、键盘、窗口变化）超过 1dp 就关闭
                        if (press != null && old != null && (kotlin.math.abs(old.top - r.top) > density.density || kotlin.math.abs(old.left - r.left) > density.density)) press = null
                    }
                    .clip(shape)
                    .background(if (user) Muse.userBubble else Color.Transparent)
                    .combinedClickable(
                        onClickLabel = null, onLongClickLabel = tr(R.string.more_options),
                        onClick = {},
                        onDoubleClick = if (canReact) ({ haptic.performHapticFeedback(HapticFeedbackType.LongPress); react("❤️") }) else null, // 双击 Familiar 的消息切换 ❤️（react-core §11、client-surfaces：Muse 只在 Android 有；规格 RU-A1-8）。气泡里的链接自己消费点按，按 Compose 事件顺序点链接不等双击判定（未真机验证）
                        onLongClick = {
                            val b = bounds ?: return@combinedClickable
                            if (!(canReact || canReply || canCopy || canDelete)) return@combinedClickable
                            val f = pressFrame(b, viewport.rect) ?: return@combinedClickable
                            haptic.performHapticFeedback(HapticFeedbackType.LongPress); press = f
                        },
                    )
                    .semantics {
                        contentDescription = (if (user) tr(R.string.me_prefix) else tr(R.string.muse_prefix, name)) + (external?.joinToString(" ") { it.label ?: it.text } ?: Md.plain(m.body)) +
                            (if (m.streaming) tr(R.string.typing_suffix) else "") + (if (when_.isNotBlank()) tr(R.string.a11y_time_sep, when_) else "")
                        customActions = actions
                    }
                    .padding(horizontal = 14.dp, vertical = 10.dp)
            // 用户文字按纯文本显示，只把网址变成链接（E07）；Familiar 的按聊天排版渲染 markdown（E09–E16），Core 地址的正文图片画成图（E16）
            // 超长的已收完消息先只渲染开头，点「展开全文」再整条渲染（ui/LongText.kt）
            val preview = remember(m.body, m.streaming, expanded) { if (external == null) LongText.preview(m.body, m.streaming, expanded) else null }
            val body = preview ?: m.body
            val content: @Composable (Modifier) -> Unit = { mod ->
                if (user) ExternalUserText(external ?: listOf(ExternalPart(body)), mod)
                else MarkdownText(
                    body, color = Muse.text, style = MuseType.body, cursorAlpha = cursor, chat = true, modifier = mod,
                    image = { b -> ChatImage.ofMarkdown(b.alt, b.url)?.let { ImageGrid(listOf(it)) } ?: Text(Md.inline("[${b.alt.ifBlank { Md.shortUrl(b.url) }}](${b.url})", Muse.link, Muse.fill, false), style = MuseType.body) },
                )
            }
            if (preview == null) content(bubbleMod)
            else androidx.compose.foundation.layout.Column(bubbleMod) {
                content(Modifier)
                Text(tr(R.string.long_fold_expand), style = MuseType.list, color = if (user) Muse.userLink else Muse.link,
                    modifier = Modifier.clickable(role = Role.Button) { expanded = true }.padding(vertical = 12.dp))
            }
            badge?.invoke(this)
        }
    }
    press?.let { f ->
        MessageActionsOverlay(
            f, user, m.createdAt, corners = Corners.group(user, joinTop, joinBottom, 16f, round = true), canReact = canReact, reaction = mine, canReply = canReply, canCopy = canCopy,
            onReact = { e -> press = null; react(e) }, onMore = { press = null; picker = true },
            onReply = { press = null; reply() }, onCopy = { press = null; copy() }, onDismiss = { press = null },
            canDelete = canDelete, onDelete = { press = null; confirmDelete = true },
            canSelect = canSelect, onSelect = { press = null; selecting = true },
            canCopyMd = canCopyMd, onCopyMd = { press = null; copyMd() },
            mute = muteLabel, muteDone = muted, onMute = { press = null; g.scope.launch { if (muteMessage(g, snack, m.id)) muted = true } },
            source = if (user) null else m.modelSource?.takeIf { !m.streaming }?.let { ModelSourceLogic.line(it, { n -> tr(R.string.mdl_from_fmt, n) }, tr(R.string.mdl_platform), tr(R.string.mdl_paid)) },
        )
    }
    if (selecting) SelectTextDialog(selectText, onDismiss = { selecting = false })
    if (confirmDelete) DeleteMessageDialog(onConfirm = { confirmDelete = false; vm.deleteMessage(m) }, onDismiss = { confirmDelete = false }, preview = { vm.deletePreview("messages.delete_preview", "message_id", m.id) })
    if (picker) ReactionPickerSheet(mine, onPick = { e -> picker = false; react(e) }, onDismiss = { picker = false })
}

/** 流式光标透明度：1 秒一明一暗硬切（与 web steps(1) 一致，MC-05）；减弱动效时常亮。 */
@Composable
fun blinkingCursor(): Float {
    if (LocalReduceMotion.current) return 1f
    val tr = rememberInfiniteTransition(label = "cursor")
    return tr.animateFloat(1f, 0f, infiniteRepeatable(keyframes { durationMillis = 1000; 1f at 0; 1f at 499; 0f at 500; 0f at 999 }), label = "ca").value
}

fun copyText(ctx: Context, text: String) {
    val cm = ctx.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
    cm.setPrimaryClip(ClipData.newPlainText("Familiar", text))
}

fun runningActivity(m: ChatMsg): ToolCall? = ChatLogic.runningTool(m)

/** 工具运行中 / 后台处理中的一行淡色提示（type-caption、textTertiary、微光；减弱动效时静态）：不显示工具名、参数和返回值。任务理解条的「正在按这个理解做」也用它（ui/BriefBar.kt）。 */
@Composable
fun ToolActivity(text: String, modifier: Modifier = Modifier.padding(start = 6.dp, top = 4.dp, bottom = 2.dp)) {
    val reduce = LocalReduceMotion.current
    // 同 web .shimmer-text：tertiary→primary→tertiary 的渐变从右往左扫，2 s 一圈、匀速；减弱动效时静态 tertiary
    var w by remember { mutableFloatStateOf(0f) }
    val x = if (reduce) 0f else rememberInfiniteTransition(label = "act").animateFloat(1f, -1f, infiniteRepeatable(tween(2000, easing = LinearEasing)), label = "ax").value
    val style = if (reduce || w <= 0f) MuseType.caption.copy(color = Muse.textTertiary)
        else MuseType.caption.copy(brush = Brush.linearGradient(
            0.3f to Muse.textTertiary, 0.5f to Muse.text, 0.7f to Muse.textTertiary,
            start = Offset(x * w, 0f), end = Offset(x * w + 2 * w, 0f), tileMode = TileMode.Clamp,
        ))
    Text(
        text, style = style, onTextLayout = { w = it.size.width.toFloat() },
        modifier = modifier.semantics { contentDescription = text },
    )
}

fun toolActivity(name: String): String = tr(toolActivityRes(name))

/** 工具名 → 活动行文案的资源 id。Core 实际发的是 web_search / web_fetch.open（browser.search / open 是给模型的别名），要和 browser.* 一样分开说（0.3.9.1 冒烟 A4） */
fun toolActivityRes(name: String): Int {
    val n = name.replace("pam__", "pam.")
    return when (n) {
        "cron.add" -> R.string.act_cron_add
        "cron.update" -> R.string.act_cron_update
        "cron.remove" -> R.string.act_cron_remove
        "cron.list" -> R.string.act_cron_list
        "device.list" -> R.string.act_device_list
        "device.invoke" -> R.string.act_device_invoke
        "browser.search", "web_search" -> R.string.act_search
        "browser.open", "web_fetch", "web_fetch.open" -> R.string.act_open_page
        "browser.browse", "web_fetch.find", "web_fetch.cite" -> R.string.act_browse
        "phone.use" -> R.string.act_phone
        "browser.windows" -> R.string.act_windows
        "pam.exec" -> R.string.act_generic
        "subagent.spawn" -> R.string.act_subagent_spawn
        "subagent.list" -> R.string.act_subagent_list
        "pam.memory_search", "pam.memory_get", "pam.memory_explain" -> R.string.act_memory
        "pam.read" -> R.string.act_read
        "pam.write", "pam.edit" -> R.string.act_notes
        "pam.context_fetch", "chat.read_messages" -> R.string.act_chat_history
        "pam.skill_search", "pam.connector_search" -> R.string.act_figuring
        "pam.create_options" -> R.string.act_options
        "todo.write" -> R.string.act_todo
        "message.send" -> R.string.act_message
        "artifact.create" -> R.string.act_make
        "artifact.create_letter" -> R.string.act_letter
        "artifact.create_file" -> R.string.act_make_file
        "artifact.create_web_static" -> R.string.act_make_site
        "artifact.edit" -> R.string.act_artifact_edit
        "artifact.inspect" -> R.string.act_artifact_inspect
        "artifact.list" -> R.string.act_artifact_list
        "artifact.delete" -> R.string.act_artifact_delete
        "widget.create_link" -> R.string.act_card
        "widget.create_list" -> R.string.act_list
        "idea.list" -> R.string.act_ideas
        "idea.present" -> R.string.act_idea_present
        "feed.prompt_get" -> R.string.act_feed_settings
        "feed.prompt_update" -> R.string.act_feed_adjust
        "feed.unit_list" -> R.string.act_feed
        "artifact.publish" -> R.string.act_publish
        "widget.create_image" -> R.string.act_image
        "widget.create_map" -> R.string.act_map
        "artifact.status", "artifact.list_actions" -> R.string.act_artifact_inspect
        "artifact.invoke_action" -> R.string.act_artifact_action
        "cron.add_artifact_action" -> R.string.act_cron_add
        "proactive.settings" -> R.string.act_proactive_settings
        "cron.runs" -> R.string.act_cron_runs
        "pam.memory_note" -> R.string.act_memory_note
        "pam.run_explain" -> R.string.act_run_explain
        "forget.plan" -> R.string.act_forget_plan
        "forget.confirm" -> R.string.act_forget
        "user_goal.create" -> R.string.act_goal_create
        "user_goal.update" -> R.string.act_goal_update
        "user_goal.add_update" -> R.string.act_goal_progress
        "user_goal.list", "user_goal.get" -> R.string.act_goal_list
        "user_goal.dismiss_lead" -> R.string.act_memory_note
        // 命名空间兜底：先按完整前缀（user_goal），再按第一个 '_' 前（memory_xxx → memory）；与 web ACTIVITY_NS 同规则
        else -> when (n.removePrefix("pam.").substringBefore('.').let { if (it == "user_goal") it else it.substringBefore('_') }) {
            "cron", "tasks" -> R.string.act_cron_add
            "device" -> R.string.act_device_list
            "browser", "web" -> R.string.act_browse
            "subagent" -> R.string.act_subagent_spawn
            "memory" -> R.string.act_memory
            "user_goal" -> R.string.act_goal_list
            "feed" -> R.string.act_feed
            "artifact" -> R.string.act_make
            "forget" -> R.string.act_forget
            "idea" -> R.string.act_ideas
            else -> R.string.act_generic
        }
    }
}

// 完整引用默认折叠；没有标记的旧消息仍走原来的纯文字显示。
internal data class ExternalPart(val text: String, val label: String? = null)

internal fun splitExternal(text: String): List<ExternalPart> {
    val pattern = Regex("""<<<外部内容 id="([^"\n]+)">>>\n([^\n]*)\n([\s\S]*?)\n<<<外部内容结束 id="\1">>>""")
    val parts = mutableListOf<ExternalPart>()
    var last = 0
    pattern.findAll(text).forEach { m ->
        // Core 在完整引用前拼接两个换行。分段后由布局留间距，保留用户正文内部的换行和缩进。
        val plain = text.substring(last, m.range.first).removeSuffix("\n\n")
        if (plain.isNotBlank()) parts.add(ExternalPart(plain))
        parts.add(ExternalPart(m.groupValues[3], m.groupValues[2]))
        last = m.range.last + 1
    }
    if (last < text.length) parts.add(ExternalPart(text.substring(last)))
    return parts
}

@Composable
private fun ExternalUserText(parts: List<ExternalPart>, modifier: Modifier) {
    Column(modifier, verticalArrangement = Arrangement.spacedBy(4.dp)) {
        parts.forEach { part ->
            if (part.label == null) Text(Md.linkify(part.text, Muse.userLink), style = MuseType.body.copy(color = Muse.userText))
            else {
                var open by remember(part) { mutableStateOf(false) }
                Row(
                    Modifier.clickable(role = Role.Button,
                        onClickLabel = tr(if (open) R.string.tr_collapse else R.string.tr_expand)) { open = !open }
                        .semantics { stateDescription = tr(if (open) R.string.expanded else R.string.collapsed) }
                        .padding(vertical = 2.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(2.dp),
                ) {
                    Icon(if (open) FamiliarIcons.expand else FamiliarIcons.chev, null, Modifier.size(14.dp), tint = Muse.textSecondary)
                    Text(if (open && part.label.isNotBlank()) part.label else tr(R.string.card_sources),
                        style = MuseType.caption, color = Muse.textSecondary)
                }
                if (open) Text(Md.linkify(part.text, Muse.userLink), style = MuseType.bodyCompact.copy(color = Muse.userText),
                    modifier = Modifier.padding(start = 16.dp))
            }
        }
    }
}

// Android 长按浮层（B:react-ui RU-A1 RU-M4）：全屏压暗，只露出被按气泡的可见部分（与消息列表可见区求交集，被截断那侧圆角归 0）；
// Familiar 的气泡上方贴快捷心情胶囊，下方贴菜单卡（时间行 / 回复 / 复制 / 删除，删除在最后、红色）。都贴着被按的气泡，放不下就翻面，左右夹在屏内 8dp。
// 列表滚动 / 气泡移动 / 窗口变化 / 退到后台 / 返回 都关闭。修 F27：以前 DropdownMenu 锚在整条长气泡上，被夹到窗口左上角
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.geometry.RoundRect
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathFillType
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.layout.Layout
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.layout.positionOnScreen
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalLayoutDirection
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.platform.LocalLifecycleOwner
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.Constraints
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.compose.ui.window.DialogWindowProvider
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import kotlin.math.roundToInt

/** 消息列表在屏幕上的可见矩形（屏幕坐标）：长按时与气泡求交集得到「可见框」。只在长按回调里读，所以不是快照状态：
 *  键盘弹起时列表每帧变高度，存成状态会让整个聊天页和可见气泡每帧重组，键盘就跟着一帧帧慢慢升上来 */
class ChatViewport { var rect: Rect? = null }
val LocalChatViewport = staticCompositionLocalOf { ChatViewport() }

/** 被按条目的四个圆角（dp，左上 / 右上 / 右下 / 左下）：取它实际的分组形状（groupShape），挖空才贴得住 */
data class Corners(val tl: Float, val tr: Float, val br: Float, val bl: Float, val round: Boolean = false) { // round：普通圆弧（图片块），否则超椭圆
    companion object {
        fun all(r: Float) = Corners(r, r, r, r)
        /** 与 groupShape 同规则：作者一侧贴邻的角是 6；round 同 groupShape */
        fun group(user: Boolean, joinTop: Boolean, joinBottom: Boolean, big: Float = 22f, round: Boolean = false): Corners {
            val small = 6f
            return if (user) Corners(big, if (joinTop) small else big, if (joinBottom) small else big, big, round)
            else Corners(if (joinTop) small else big, big, big, if (joinBottom) small else big, round)
        }
    }
}

/** 消息视口只限制被强调的可见部分，菜单可以使用整个窗口的安全区域。 */
data class PressFrame(val bubble: Rect, val frame: Rect)

fun pressFrame(bubble: Rect, viewport: Rect?): PressFrame? {
    val v = viewport ?: bubble
    val f = Rect(maxOf(bubble.left, v.left), maxOf(bubble.top, v.top), minOf(bubble.right, v.right), minOf(bubble.bottom, v.bottom))
    return if (f.width <= 0f || f.height <= 0f) null else PressFrame(bubble, f)
}

@Composable
fun MessageActionsOverlay(
    press: PressFrame, user: Boolean, time: String?, corners: Corners,
    canReact: Boolean, reaction: String?, canReply: Boolean, canCopy: Boolean,
    onReact: (String) -> Unit, onMore: () -> Unit, onReply: () -> Unit, onCopy: () -> Unit, onDismiss: () -> Unit,
    canDelete: Boolean = false, onDelete: () -> Unit = {},
    canSelect: Boolean = false, onSelect: () -> Unit = {}, // 选择文本（Muse 移动端长按菜单的 Select，react-ui 审查第三轮）
    canCopyMd: Boolean = false, onCopyMd: () -> Unit = {}, // 复制 Markdown 原文（「复制」去掉了记号；思路出自 nanoMuse ui/chat/MarkdownClipboard.kt）
    source: String? = null, // 这条回复用的模型来源「来自 X」：菜单时间行下面一行，回复下面不标
    mute: String? = null, muteDone: Boolean = false, onMute: () -> Unit = {}, // 「这类事以后不用管」：正文气泡上的（label.mute）；卡上的走 items
    items: List<CardMenuItem> = emptyList(), onItem: (CardMenuItem) -> Unit = {}, // 卡的「⋯」菜单：Core 声明的项（删除 / 不再提醒），点了交给 onItem
) {
    val density = LocalDensity.current
    var origin by remember { mutableStateOf<Offset?>(null) }
    // 切后台关闭
    val owner = LocalLifecycleOwner.current
    DisposableEffect(owner) {
        val obs = LifecycleEventObserver { _, e -> if (e == Lifecycle.Event.ON_STOP) onDismiss() }
        owner.lifecycle.addObserver(obs); onDispose { owner.lifecycle.removeObserver(obs) }
    }
    // 宿主仍可能显示键盘，保留它的安全区，同时避开弹窗自己的系统栏。
    val root = LocalView.current.rootView
    val rootAt = remember(root, press) { IntArray(2).also { root.getLocationOnScreen(it) } }
    val safe = WindowInsets.safeDrawing
    val direction = LocalLayoutDirection.current
    Dialog(onDismissRequest = onDismiss, properties = DialogProperties(usePlatformDefaultWidth = false, decorFitsSystemWindows = false)) {
        // 全屏绘制带气泡挖空的遮罩，关闭系统整窗压暗，避免把高亮气泡一起压暗。
        val window = (LocalView.current.parent as? DialogWindowProvider)?.window
        SideEffect { if (window != null && window.attributes.dimAmount != 0f) window.setDimAmount(0f) }
        val dialogSafe = WindowInsets.safeDrawing
        Box(Modifier.fillMaxSize().onGloballyPositioned { origin = it.positionOnScreen() }) {
            val o = origin ?: return@Box
            val f = press.frame.translate(-o.x, -o.y)
            val b = press.bubble
            val highlight = remember(press) { mutableStateOf(false) }
            fun px(v: Float) = with(density) { v.dp.toPx() }
            val cutTop = press.frame.top > b.top + 0.5f // 被截断的那侧圆角归 0（同 Muse B8）
            val cutBot = press.frame.bottom < b.bottom - 0.5f
            // 压暗，在可见框处挖空
            Canvas(Modifier.fillMaxSize().clickable(remember { MutableInteractionSource() }, null, onClickLabel = null) { onDismiss() }) {
                val p = Path().apply {
                    fillType = PathFillType.EvenOdd
                    addRect(Rect(Offset.Zero, size))
                    // 短屏的操作菜单可能跨过原消息。此时整层压暗，避免正文从表情和菜单之间穿出来。
                    if (!highlight.value) return@apply
                    if (corners.round) addRoundRect(RoundRect(f,
                        CornerRadius(if (cutTop) 0f else px(corners.tl)), CornerRadius(if (cutTop) 0f else px(corners.tr)),
                        CornerRadius(if (cutBot) 0f else px(corners.br)), CornerRadius(if (cutBot) 0f else px(corners.bl))))
                    else {
                        // 挖空与条目同形（groupShape 默认超椭圆）：四角按物理方向给，用 Ltr 生成
                        fun c(v: Float, cut: Boolean) = if (cut) 0.dp else v.dp
                        val hole = SquircleShape(c(corners.tl, cutTop), c(corners.tr, cutTop), c(corners.br, cutBot), c(corners.bl, cutBot))
                            .createOutline(f.size, androidx.compose.ui.unit.LayoutDirection.Ltr, density)
                        addPath((hole as androidx.compose.ui.graphics.Outline.Generic).path, f.topLeft)
                    }
                }
                drawPath(p, Muse.text.copy(alpha = 0.32f))
            }
            val pad = with(density) { 8.dp.roundToPx() }
            val gapPill = with(density) { 12.dp.roundToPx() }
            val gapCard = with(density) { 8.dp.roundToPx() }
            val showPill = canReact && !user
            val showCard = canReply || canCopy || canDelete || canSelect || mute != null || items.isNotEmpty()
            BoxWithConstraints(Modifier.fillMaxSize()) {
                val left = maxOf(rootAt[0] + safe.getLeft(density, direction) - o.x.roundToInt(), dialogSafe.getLeft(density, direction)) + pad
                val right = minOf(rootAt[0] + root.width - safe.getRight(density, direction) - o.x.roundToInt(), constraints.maxWidth - dialogSafe.getRight(density, direction)) - pad
                val top = maxOf(rootAt[1] + safe.getTop(density) - o.y.roundToInt(), dialogSafe.getTop(density)) + pad
                val bottom = minOf(rootAt[1] + root.height - safe.getBottom(density) - o.y.roundToInt(), constraints.maxHeight - dialogSafe.getBottom(density)) - pad
                val compact = showPill && showCard && bottom - top < with(density) { 184.dp.roundToPx() }
                // 四项常用操作各保留 48dp，横屏空间不足时只收紧时间和分隔线的留白。
                val tight = bottom - top < with(density) { (if (showPill && !compact) 300.dp else 244.dp).roundToPx() }
                Layout(content = {
                    if (showPill && !compact) QuickReactionsRow(reaction, onReact, onMore) else Box(Modifier.size(0.dp))
                    if (showCard) {
                        // 极矮窗口优先露出操作，把表情放在后面，整组可滚动。
                        Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            MenuCard(time, canReply, canCopy, canDelete, onReply, onCopy, onDelete, canSelect, onSelect, canCopyMd, onCopyMd, source, mute, muteDone, onMute, items, onItem, tight)
                            if (compact) QuickReactionsRow(reaction, onReact, onMore)
                        }
                    } else Box(Modifier.size(0.dp))
                }, modifier = Modifier.fillMaxSize()) { ms, c ->
                    val loose = Constraints(maxWidth = (right - left).coerceAtLeast(0), maxHeight = (bottom - top).coerceAtLeast(0))
                    val pill = ms[0].measure(loose)
                    val card = ms[1].measure(loose.copy(maxHeight = (loose.maxHeight - pill.height - if (pill.height > 0) gapCard else 0).coerceAtLeast(0)))
                    fun fitY(y: Int, h: Int) = y.coerceIn(top, (bottom - h).coerceAtLeast(top))
                    layout(c.maxWidth, c.maxHeight) {
                        fun x(w: Int) = (if (user) f.right.roundToInt() - w else f.left.roundToInt()).coerceIn(left, (right - w).coerceAtLeast(left))
                        // 胶囊：贴可见框上沿，上方放不下就放到下沿下方
                        var py = f.top.roundToInt() - gapPill - pill.height
                        val pillBelow = py < top
                        if (pillBelow) py = f.bottom.roundToInt() + gapPill
                        // 菜单卡：贴可见框下沿，下方放不下就放到上方（和胶囊同侧时排在胶囊外侧）
                        var cy = (if (pillBelow && pill.height > 0) py + pill.height + gapCard else f.bottom.roundToInt() + gapCard)
                        if (cy + card.height > bottom) cy = (if (!pillBelow && pill.height > 0) py - gapCard else f.top.roundToInt() - gapCard) - card.height
                        py = fitY(py, pill.height)
                        cy = fitY(cy, card.height)
                        // 长消息占满可见区时，锚点两侧都放不下，菜单与快捷反应改为上下堆叠。
                        if (pill.height > 0 && cy < py + pill.height + gapCard && cy + card.height + gapCard > py) {
                            py = fitY(py, pill.height + gapCard + card.height)
                            cy = py + pill.height + gapCard
                        }
                        fun overlaps(y: Int, height: Int) = height > 0 && y < f.bottom && y + height > f.top
                        highlight.value = !overlaps(py, pill.height) && !overlaps(cy, card.height)
                        if (pill.height > 0) pill.place(IntOffset(x(pill.width), py))
                        if (card.height > 0) card.place(IntOffset(x(card.width), cy))
                    }
                }
            }
        }
    }
}

@Composable
private fun MenuCard(time: String?, canReply: Boolean, canCopy: Boolean, canDelete: Boolean, onReply: () -> Unit, onCopy: () -> Unit, onDelete: () -> Unit,
                     canSelect: Boolean = false, onSelect: () -> Unit = {}, canCopyMd: Boolean = false, onCopyMd: () -> Unit = {}, source: String? = null,
                     mute: String? = null, muteDone: Boolean = false, onMute: () -> Unit = {},
                     items: List<CardMenuItem> = emptyList(), onItem: (CardMenuItem) -> Unit = {}, tight: Boolean) {
    val shape = RoundedCornerShape(16.dp)
    val inset = if (tight) 2.dp else 6.dp
    Column(Modifier.width(228.dp).clip(shape).background(Muse.elevated).border(1.dp, Muse.divider, shape).padding(vertical = inset)) {
        val t = Reactions.menuTime(time)
        // 时间与来源合为一组，和可点击的操作分开。
        if (t.isNotEmpty()) Text(t, style = MuseType.caption.copy(color = Muse.textTertiary), modifier = Modifier.padding(start = 16.dp, end = 16.dp, top = inset, bottom = if (source.isNullOrEmpty()) inset else 0.dp))
        // 这条回复用的模型来源：只在这里一行
        if (!source.isNullOrEmpty()) Text(source, style = MuseType.caption.copy(color = Muse.textTertiary), maxLines = 1, overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis,
            modifier = Modifier.padding(start = 16.dp, end = 16.dp, top = if (t.isEmpty()) inset else 2.dp, bottom = inset))
        if (t.isNotEmpty() || !source.isNullOrEmpty()) Box(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = if (tight) 1.dp else 4.dp).height(1.dp).background(Muse.divider))
        if (canReply) MenuRow(tr(R.string.reply), FamiliarIcons.reply, onReply)
        if (canCopy) MenuRow(tr(R.string.copy), FamiliarIcons.copy, onCopy)
        if (canCopyMd) MenuRow(tr(R.string.copy_markdown), FamiliarIcons.copy, onCopyMd)
        if (canSelect) MenuRow(tr(R.string.select_text), FamiliarIcons.textSelect, onSelect)
        if (mute != null) {
            if (muteDone) Text(tr(R.string.pc_mute_done), style = MuseType.caption.copy(color = Muse.textTertiary), modifier = Modifier.padding(horizontal = 16.dp, vertical = 6.dp))
            else MenuRow(mute, FamiliarIcons.bell, onMute)
        }
        if (canDelete) MenuRow(tr(R.string.delete), FamiliarIcons.trash, onDelete, danger = true)
        items.forEach { i ->
            if (i.done) Text(tr(R.string.pc_mute_done), style = MuseType.caption.copy(color = Muse.textTertiary), modifier = Modifier.padding(horizontal = 16.dp, vertical = 6.dp))
            else MenuRow(i.label, if (i.id == "mute") FamiliarIcons.bell else FamiliarIcons.trash, { onItem(i) }, danger = i.danger)
        }
    }
}

@Composable
private fun MenuRow(text: String, icon: ImageVector, onClick: () -> Unit, danger: Boolean = false) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = 48.dp).clickable(onClickLabel = text, role = Role.Button, onClick = onClick).padding(horizontal = 16.dp, vertical = 8.dp),
        verticalAlignment = androidx.compose.ui.Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Icon(icon, null, Modifier.size(20.dp), tint = if (danger) Muse.destructive else Muse.textSecondary)
        Text(text, style = MuseType.list, color = if (danger) Muse.destructive else Muse.text)
    }
}

/** 删除确认（msg-delete）：照会话删除的 AlertDialog 样式（SessionActions.kt），「删除」红色 */
@Composable
fun DeleteMessageDialog(onConfirm: () -> Unit, onDismiss: () -> Unit, card: Boolean = false, preview: suspend () -> List<String> = { emptyList() }) {
    val doing by androidx.compose.runtime.produceState(emptyList<String>()) { value = preview() }
    androidx.compose.material3.AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(tr(if (card) R.string.msg_card_delete_q else R.string.msg_delete_q)) },
        text = {
            Column {
                Text(tr(if (card) R.string.msg_card_delete_body else R.string.msg_delete_body, assistantName()), style = MuseType.body) // card：只删这张卡，产物还在产物页 // 助手名取 IDENTITY（与眉标、预览卡同一来源）
                DoingLine(doing)
            }
        },
        confirmButton = { androidx.compose.material3.TextButton(onConfirm) { Text(tr(R.string.delete), color = Muse.destructive) } },
        dismissButton = { androidx.compose.material3.TextButton(onDismiss) { Text(tr(R.string.cancel)) } },
        containerColor = Muse.surface,
    )
}

/** 选择文本（Muse 移动端长按菜单 Select）：全屏弹层里放这条的纯文字，可以只选一部分复制；系统选择工具栏负责复制 / 分享 */
@Composable
fun SelectTextDialog(text: String, onDismiss: () -> Unit) {
    androidx.compose.ui.window.Dialog(onDismissRequest = onDismiss, properties = androidx.compose.ui.window.DialogProperties(usePlatformDefaultWidth = false)) {
        Column(Modifier.fillMaxSize().background(Muse.surface)) {
            Row(Modifier.fillMaxWidth().height(56.dp).padding(horizontal = 4.dp), verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
                val close = tr(R.string.close)
                androidx.compose.material3.IconButton(onClick = onDismiss) { Icon(FamiliarIcons.close, close, tint = Muse.text) }
                Text(tr(R.string.select_text), style = MuseType.cardTitle, modifier = Modifier.padding(start = 4.dp))
            }
            androidx.compose.foundation.text.selection.SelectionContainer(Modifier.weight(1f).fillMaxWidth().verticalScroll(rememberScrollState()).padding(horizontal = 20.dp, vertical = 8.dp)) {
                Text(text, style = MuseType.body, color = Muse.text)
            }
        }
    }
}

/** 删除确认里多出的一行：Core 说还在做的事（回复、排着的话、手机任务、待批卡、子任务），删除会先停下和作废 */
@Composable
fun DoingLine(doing: List<String>) {
    if (doing.isNotEmpty()) Text(tr(R.string.del_doing_fmt, doing.joinToString(tr(R.string.del_doing_sep))), style = MuseType.body, modifier = Modifier.padding(top = 8.dp))
}

/** 定时任务、目标的删除确认里同一行：打开时问一次 Core（tasks.delete_preview / goals.delete_preview），问不到就不显示 */
@Composable
fun DeleteDoing(method: String, key: String, id: String) {
    val g = LocalGraph.current
    val doing by androidx.compose.runtime.produceState(emptyList<String>(), method, id) {
        value = runCatching {
            g.client.request(method, dev.yoli.pam.proto.jsonOf(key to id), timeoutMs = 5_000, waitConnectedMs = 0)
                .let { r -> (r["doing"] as? kotlinx.serialization.json.JsonArray).orEmpty().mapNotNull { (it as? kotlinx.serialization.json.JsonPrimitive)?.content } }
        }.getOrDefault(emptyList())
    }
    DoingLine(doing)
}

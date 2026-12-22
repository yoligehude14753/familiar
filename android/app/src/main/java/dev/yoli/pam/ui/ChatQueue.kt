// 排队列表（T-019，docs/design/chat-queue.md；规则在 QueueLogic，与 web components/QueueTray 同一套）：输入框上方，回复进行中发的话排在这里。
// 每行标记 排队 / 插入（delivery）；安卓：每行常驻「立即发送」，排队的另有「插入」（改成插入，chat.queue.steer_now），编辑 / 删除 / 移到新旁聊在「更多」和长按菜单里；左边手柄拖动改顺序（读屏有上移 / 下移）。
// 两条以上有标题「排着 N 条」，可折叠；编辑中的行标「编辑中」、不能拖，Core 也不会自动发它。
package dev.yoli.pam.ui

import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.gestures.detectVerticalDragGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.layout
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.semantics.CustomAccessibilityAction
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.customActions
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.tr

class QueueActs(
    val sendNow: (String) -> Unit, val steerNow: (String) -> Unit, val edit: (QueuedMsg) -> Unit, val remove: (String) -> Unit,
    val reorder: (List<String>) -> Unit, val toSide: (String) -> Unit, val retry: (String) -> Unit,
)

fun queueLabel(q: QueuedMsg): String = when (val l = QueueLogic.label(q)) {
    is QueueLogic.Label.Text -> l.text
    is QueueLogic.Label.Images -> tr(R.string.q_images_fmt, l.n)
    is QueueLogic.Label.Files -> tr(R.string.q_files_fmt, l.n)
}

@Composable
fun QueueTray(items: List<QueuedMsg>, editingId: String?, acts: QueueActs) {
    if (items.isEmpty()) return
    var open by remember { mutableStateOf(true) }
    var dragId by remember { mutableStateOf<String?>(null) }
    var dy by remember { mutableStateOf(0f) }
    val heights = remember { mutableStateMapOf<String, Int>() }
    val ids = items.map { it.id }
    fun move(id: String, to: Int) { val next = QueueLogic.move(ids, id, to); if (next != ids) acts.reorder(next) }
    val titled = items.size >= 2
    val shape = RoundedCornerShape(16.dp)
    Column(
        Modifier.fillMaxWidth().layout { measurable, constraints ->
            // 队列先于输入框测量。键盘弹起后最多占余高一半，并保留输入框与上下边距。
            val max = minOf(constraints.maxHeight / 2, (constraints.maxHeight - 132.dp.roundToPx()).coerceAtLeast(0))
            val tray = measurable.measure(constraints.copy(maxHeight = max))
            layout(tray.width, tray.height) { tray.place(0, 0) }
        }.padding(start = ChatGutter, end = ChatGutter, top = 4.dp).clip(shape).background(Muse.surface).border(1.dp, Muse.divider, shape)
            .semantics { contentDescription = tr(R.string.q_region) },
    ) {
        if (titled) Row(
            Modifier.fillMaxWidth().heightIn(min = 44.dp).clickable { open = !open }.semantics { stateDescription = tr(if (open) R.string.expanded else R.string.collapsed) }
                .padding(horizontal = 16.dp, vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(tr(R.string.q_title_fmt, items.size), style = MuseType.caption.copy(color = Muse.textSecondary))
            Spacer(Modifier.width(4.dp))
            Icon(FamiliarIcons.expand, null, tint = Muse.textTertiary, modifier = Modifier.size(14.dp).rotate(if (open) 180f else 0f))
        }
        if (open || !titled) Column(
            Modifier.fillMaxWidth().heightIn(max = 280.dp).verticalScroll(rememberScrollState()).padding(6.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            items.forEachIndexed { i, q ->
                val editing = q.id == editingId
                val draggable = !editing && !q.local && items.size > 1
                val h = (heights[q.id] ?: 1).toFloat()
                Box(
                    Modifier.onGloballyPositioned { heights[q.id] = it.size.height }
                        .graphicsLayer { if (dragId == q.id) { translationY = dy; shadowElevation = 12f } },
                ) {
                    QueueRow(q, editing, i, items.size, acts,
                        grip = if (!draggable) null else Modifier.pointerInput(q.id, i, ids, h) {
                            detectVerticalDragGestures(
                                onDragStart = { dragId = q.id; dy = 0f },
                                onDragEnd = { val steps = kotlin.math.round(dy / h).toInt(); dragId = null; dy = 0f; if (steps != 0) move(q.id, i + steps) },
                                onDragCancel = { dragId = null; dy = 0f },
                            ) { ch, amt -> ch.consume(); dy += amt }
                        },
                        moves = if (!draggable) emptyList() else listOfNotNull(
                            if (i > 0) CustomAccessibilityAction(tr(R.string.q_move_up)) { move(q.id, i - 1); true } else null,
                            if (i < items.size - 1) CustomAccessibilityAction(tr(R.string.q_move_down)) { move(q.id, i + 1); true } else null,
                        ))
                }
            }
        }
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun QueueRow(q: QueuedMsg, editing: Boolean, index: Int, count: Int, acts: QueueActs, grip: Modifier?, moves: List<CustomAccessibilityAction>) {
    var menu by remember(q.id, editing) { mutableStateOf(false) }
    val pending = q.local && q.error == null
    val label = queueLabel(q)
    Column(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(if (editing) Muse.accentSoft else Muse.fill)
            .combinedClickable(enabled = !editing && !pending, onClickLabel = tr(R.string.q_more), onLongClickLabel = tr(R.string.q_more), onClick = { menu = true }, onLongClick = { menu = true })
            .semantics { if (moves.isNotEmpty()) customActions = moves }
            .padding(start = 4.dp, end = 10.dp, top = 8.dp, bottom = 8.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            if (count > 1) Box(
                Modifier.size(44.dp).let { if (grip != null) it.then(grip) else it }.semantics { contentDescription = tr(R.string.q_drag) },
                contentAlignment = Alignment.Center,
            ) { Icon(FamiliarIcons.grip, null, tint = Muse.textTertiary.copy(alpha = if (grip != null) 1f else 0.35f), modifier = Modifier.size(16.dp)) }
            else Spacer(Modifier.width(10.dp))
            Text(
                (if (editing) tr(R.string.q_editing) + " · " else "") + tr(SteerLogic.modeLabel(if (q.steer) SteerLogic.STEER else SteerLogic.QUEUE)) + " · " + label,
                style = MuseType.body.copy(color = Muse.text), maxLines = 2, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f),
            )
        }
        if (editing) return@Column
        FlowRow(Modifier.padding(start = 8.dp, top = 4.dp), itemVerticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            if (q.error != null) {
                Text(q.error, style = MuseType.caption.copy(color = Muse.destructive), maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f, fill = false))
                if (q.retryable) QPill(tr(R.string.q_retry), primary = true, enabled = true) { acts.retry(q.id) }
                QPill(tr(R.string.q_delete), primary = false, enabled = true) { acts.remove(q.id) }
                return@FlowRow
            }
            QPill(tr(R.string.q_send_now), primary = true, enabled = !pending, desc = tr(R.string.q_send_now_desc)) { acts.sendNow(q.id) }
            if (!q.steer) QPill(tr(R.string.q_mode_steer), primary = false, enabled = !pending) { acts.steerNow(q.id) }
            Box {
                Box(
                    Modifier.size(44.dp).clip(CircleShape).clickable(enabled = !pending, onClickLabel = tr(R.string.q_more)) { menu = true }
                        .semantics { contentDescription = tr(R.string.q_more) },
                    contentAlignment = Alignment.Center,
                ) { Icon(FamiliarIcons.more, null, tint = Muse.textSecondary, modifier = Modifier.size(18.dp)) }
                DropdownMenu(menu, { menu = false }, containerColor = Muse.elevated, shape = RoundedCornerShape(16.dp)) {
                    QItem(tr(R.string.q_edit), FamiliarIcons.edit) { menu = false; acts.edit(q) }
                    QItem(tr(R.string.q_delete), FamiliarIcons.trash) { menu = false; acts.remove(q.id) }
                    if (QueueLogic.canMoveToSide(q)) QItem(tr(R.string.q_to_side), FamiliarIcons.side) { menu = false; acts.toSide(q.id) }
                }
            }
        }
    }
}

@Composable
private fun QItem(text: String, icon: androidx.compose.ui.graphics.vector.ImageVector, onClick: () -> Unit) =
    DropdownMenuItem(text = { Text(text, style = MuseType.body) }, onClick = onClick, leadingIcon = { Icon(icon, null, Modifier.size(18.dp), tint = Muse.textSecondary) })

@Composable
private fun QPill(t: String, primary: Boolean, enabled: Boolean, desc: String? = null, onClick: () -> Unit) {
    Box(
        Modifier.heightIn(min = 44.dp).clip(RoundedCornerShape(999.dp)).background(if (primary) Muse.primary.copy(alpha = if (enabled) 1f else 0.45f) else Muse.surface)
            .clickable(enabled = enabled, onClickLabel = desc, onClick = onClick).padding(horizontal = 10.dp, vertical = 8.dp),
        contentAlignment = Alignment.Center,
    ) { Text(t, style = MuseType.caption.copy(color = if (primary) Muse.onAccent else Muse.text)) }
}

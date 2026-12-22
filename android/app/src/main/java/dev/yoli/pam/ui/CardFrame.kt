package dev.yoli.pam.ui

import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.size
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.unit.dp
import dev.yoli.pam.Graph
import dev.yoli.pam.R
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.arr
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonPrimitive

/** 点菜单项：只调 Core 在 call 里给的现有方法（过白名单）。请求挂全局协程 g.scope（卡滑出屏幕、页面离开都不丢，同 bb129a6db），线路断了补发一次。
 *  卡怎么变不在这里：不做本地先收起，等 Core 事件（message.deleted / presentation.deleted / approval.deleted / proactive.card.updated）；
 *  只有 Core 回 not_found（它已经没有这张）时调 onGone 拿掉本地的。失败说一句。 */
fun runCardMenu(g: Graph, snack: Snack, item: CardMenuItem, onGone: () -> Unit = {}) {
    if (!CardMenuLogic.allowed(item)) return
    g.scope.launch {
        try {
            CardMenuLogic.send { g.client.request(item.method, item.params, timeoutMs = 10_000) }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            val code = (e as? RpcException)?.code
            if (CardMenuLogic.goneOnNotFound(item, code)) onGone()
            snack.show(tr(if (e is RpcException) CardMenuLogic.errorRes(item.method, code) else R.string.cc_net))
        }
    }
}

/** 旧 Core（没有 menu 字段）回退用的文字：端上自己的界面文案 */
@Composable
fun cardMenuFallbackText() = CardMenuLogic.FallbackText(
    delete = tr(R.string.delete), mute = tr(R.string.pd_mute),
    cardTitle = tr(R.string.msg_card_delete_q), cardBody = tr(R.string.msg_card_delete_body, assistantName()),
    msgTitle = tr(R.string.msg_delete_q), msgBody = tr(R.string.msg_delete_body, assistantName()),
)

/** 有确认文案的项（删除）点了先问一句；文字用 Core 给的，整条消息的删除再带上「还在做的事」那一行 */
@Composable
fun CardMenuConfirm(item: CardMenuItem, onConfirm: () -> Unit, onDismiss: () -> Unit) {
    val g = LocalGraph.current
    val doing by produceState(emptyList<String>(), item) {
        if (item.deletesWholeMessage) value = runCatching {
            g.client.request("messages.delete_preview", jsonOf("message_id" to item.params.str("message_id")), timeoutMs = 5_000, waitConnectedMs = 0)
                .arr("doing").mapNotNull { (it as? JsonPrimitive)?.content }
        }.getOrDefault(emptyList())
    }
    androidx.compose.material3.AlertDialog(
        onDismissRequest = onDismiss,
        title = { item.confirmTitle?.let { Text(it) } },
        text = { Column { item.confirmBody?.let { Text(it, style = MuseType.body) }; DoingLine(doing) } },
        confirmButton = { androidx.compose.material3.TextButton(onConfirm) { Text(item.label, color = if (item.danger) Muse.destructive else Muse.accent) } },
        dismissButton = { androidx.compose.material3.TextButton(onDismiss) { Text(tr(R.string.cancel)) } },
        containerColor = Muse.surface,
    )
}

/** 统一的卡外壳（docs/design/unified-card-shell.md §2.1）：内容区 + 右上角恒可见的「⋯」；长按卡同样打开这个菜单。
 *  菜单项只读 Core 声明的 items（CardMenuLogic.resolve 已过白名单 / 旧 Core 回退），点了 runCardMenu；没有可用项时菜单里写一句说明（⋯ 仍在）。
 *  聊天里的 presentations 卡的菜单带心情 / 回复，走 PieceActions（同样的 ⋯ + 长按）；这里给审批卡、手机任务卡、列表条目这些不在消息气泡里的卡。 */
@Composable
fun CardFrame(items: List<CardMenuItem>, modifier: Modifier = Modifier, onGone: (CardMenuItem) -> Unit = {}, content: @Composable () -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    var open by remember { mutableStateOf(false) }
    var ask by remember { mutableStateOf<CardMenuItem?>(null) }
    fun pick(i: CardMenuItem) { open = false; if (i.hasConfirm) ask = i else runCardMenu(g, snack, i) { onGone(i) } }
    Box(modifier.pointerInput(Unit) { detectTapGestures(onLongPress = { open = true }) }) {
        content()
        Box(Modifier.align(Alignment.TopEnd)) {
            androidx.compose.material3.IconButton({ open = true }, Modifier.size(44.dp)) { Icon(FamiliarIcons.more, tr(R.string.more_options), tint = Muse.textSecondary) }
            CardMenuDropdown(open, items, { open = false }, ::pick)
        }
    }
    ask?.let { i -> CardMenuConfirm(i, onConfirm = { ask = null; runCardMenu(g, snack, i) { onGone(i) } }, onDismiss = { ask = null }) }
}

/** 「⋯」展开的下拉：Core 的项；done 的（已经不再提醒）画成一句说明；一项都没有时写「现在没有可用操作」 */
@Composable
fun CardMenuDropdown(open: Boolean, items: List<CardMenuItem>, onDismiss: () -> Unit, onPick: (CardMenuItem) -> Unit) {
    DropdownMenu(open, onDismiss) {
        if (items.isEmpty()) DropdownMenuItem(text = { Text(tr(R.string.card_menu_empty), style = MuseType.caption) }, onClick = onDismiss, enabled = false)
        items.forEach { i ->
            if (i.done) DropdownMenuItem(text = { Text(tr(R.string.pc_mute_done), style = MuseType.caption) }, onClick = onDismiss, enabled = false)
            else DropdownMenuItem(text = { Text(i.label, color = if (i.danger) Muse.destructive else Muse.text) }, onClick = { onPick(i) })
        }
    }
}

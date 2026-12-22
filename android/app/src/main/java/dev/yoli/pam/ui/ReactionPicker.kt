// 心情选择器（B:react-ui RU-E1 RU-E2）
// QuickReactionsRow：快捷 6 个 + 「+」（按钮 40dp、emoji 24sp）；ReactionPickerSheet：底部弹层，高度屏幕 60%，分类页签 + 每类小标题 + 8 列网格；无搜索、无最近使用
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.launch

@Composable
fun QuickReactionsRow(current: String?, onPick: (String) -> Unit, onMore: (() -> Unit)?) {
    Row(
        Modifier.clip(RoundedCornerShape(50)).background(Muse.elevated).padding(horizontal = 6.dp, vertical = 4.dp)
            .semantics { contentDescription = tr(R.string.quick_reactions) },
        horizontalArrangement = Arrangement.spacedBy(2.dp), verticalAlignment = Alignment.CenterVertically,
    ) {
        Reactions.tray.forEach { e ->
            val sel = current == e
            Box(
                Modifier.size(40.dp).clip(CircleShape).background(if (sel) Muse.fill else Muse.elevated)
                    .clickable(onClickLabel = Reactions.quickName(e), role = Role.Button) { onPick(e) }
                    .semantics { contentDescription = Reactions.quickName(e); selected = sel },
                contentAlignment = Alignment.Center,
            ) { Text(e, fontSize = 24.sp) }
        }
        if (onMore != null) Box(
            Modifier.size(40.dp).clip(CircleShape).clickable(onClickLabel = tr(R.string.more_reactions), role = Role.Button, onClick = onMore)
                .semantics { contentDescription = tr(R.string.more_reactions) },
            contentAlignment = Alignment.Center,
        ) { Icon(FamiliarIcons.plus, null, Modifier.size(22.dp), tint = Muse.textSecondary) }
    }
}

@OptIn(ExperimentalMaterial3Api::class, ExperimentalFoundationApi::class)
@Composable
fun ReactionPickerSheet(current: String?, onPick: (String) -> Unit, onDismiss: () -> Unit) {
    val cats = Reactions.CATEGORIES
    val list = rememberLazyListState()
    val scope = rememberCoroutineScope()
    // 每类 = 1 个小标题 + N 行（8 列）；记下每类小标题的下标，页签跟着滚动高亮
    val rows = remember { cats.map { it.emojis.chunked(8) } }
    val starts = remember { rows.runningFold(0) { acc, r -> acc + 1 + r.size }.dropLast(1) }
    val active by remember { derivedStateOf { starts.indexOfLast { it <= list.firstVisibleItemIndex }.coerceAtLeast(0) } }
    val h = LocalConfiguration.current.screenHeightDp.dp * 0.6f
    ModalBottomSheet(onDismissRequest = onDismiss, containerColor = Muse.surface) {
        Column(Modifier.fillMaxWidth().height(h).semantics { contentDescription = tr(R.string.more_reactions) }) {
            Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp), horizontalArrangement = Arrangement.SpaceBetween) {
                cats.forEachIndexed { i, c ->
                    Box(
                        Modifier.size(40.dp).clip(RoundedCornerShape(10.dp)).background(if (active == i) Muse.fill else Muse.surface)
                            .clickable(onClickLabel = Reactions.categoryName(c.id), role = Role.Tab) { scope.launch { list.animateScrollToItem(starts[i]) } }
                            .semantics { contentDescription = Reactions.categoryName(c.id); selected = active == i },
                        contentAlignment = Alignment.Center,
                    ) { Text(c.icon, fontSize = 20.sp) }
                }
            }
            BoxWithConstraints(Modifier.fillMaxWidth().weight(1f).padding(horizontal = 12.dp)) {
                val cell = maxWidth / 8
                LazyColumn(state = list) {
                    cats.forEachIndexed { ci, c ->
                        stickyHeader(key = "h_${c.id}") {
                            Text(Reactions.categoryName(c.id), style = MuseType.caption.copy(color = Muse.textSecondary),
                                modifier = Modifier.fillMaxWidth().background(Muse.surface).padding(vertical = 8.dp, horizontal = 2.dp))
                        }
                        rows[ci].forEachIndexed { ri, row ->
                            item(key = "r_${c.id}_$ri") {
                                Row(Modifier.fillMaxWidth()) {
                                    row.forEach { e ->
                                        val sel = current == e
                                        Box(
                                            Modifier.size(cell).padding(2.dp).clip(RoundedCornerShape(8.dp))
                                                .then(if (sel) Modifier.border(2.dp, Muse.accent, RoundedCornerShape(8.dp)) else Modifier)
                                                .clickable(onClickLabel = tr(R.string.react_with, e), role = Role.Button) { onPick(e) }
                                                .semantics { contentDescription = tr(R.string.react_with, e); selected = sel },
                                            contentAlignment = Alignment.Center,
                                        ) {
                                            Text(e, fontSize = 26.sp)
                                            // 选中格：accent 内圈 + 右上 ✓（Muse B2，与 web .ep-cell.sel 同）
                                            if (sel) Box(Modifier.align(Alignment.TopEnd).size(14.dp).clip(CircleShape).background(Muse.accent), contentAlignment = Alignment.Center) {
                                                Icon(FamiliarIcons.check, null, Modifier.size(10.dp), tint = Color.White)
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

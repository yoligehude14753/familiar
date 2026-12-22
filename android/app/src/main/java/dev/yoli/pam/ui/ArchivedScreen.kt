// 已归档的旁聊（Overlay.Archived，sessions-rpc A-04）：抽屉「旁聊」分区的归档图标进入；每行恢复 / 删除，点行打开（在里面发消息会自动恢复）。
// 数据：ChatViewModel.loadArchived()（sessions.list {archived:true}），sessions.updated 时随抽屉一起重拉。Muse 这一页未取证，版式按本 app 其他页、文字居左。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import kotlinx.coroutines.launch

@Composable
fun ArchivedScreen(vm: ChatViewModel, onBack: () -> Unit, onOpen: (String) -> Unit) {
    val st by vm.archived.collectAsStateWithLifecycle()
    val a = rememberSessionActions(vm)
    val scope = rememberCoroutineScope()
    DisposableEffect(vm) { vm.openArchived(); onDispose { vm.closeArchived() } }
    Column(Modifier.fillMaxSize()) {
        Row(Modifier.fillMaxWidth().padding(horizontal = 6.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
            IconButton(onBack) { Icon(FamiliarIcons.back, tr(R.string.back), tint = Muse.text) }
            Text(tr(R.string.nav_archived), style = MuseType.pageTitle, maxLines = 1, overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f).padding(start = 4.dp).semantics { heading() })
        }
        val list = st.list
        when {
            st.failed -> Box(Modifier.weight(1f).fillMaxWidth()) { ErrorState("") { scope.launch { vm.loadArchived() } } } // 同 web：「没加载出来」+ 通用一句 + 重试
            list == null -> SkeletonCards(3) // 同 web Skeleton n=3
            // 与 web Empty 同：居左一行 body 次要色，不当标题、不画图标圆
            list.isEmpty() -> Text(tr(R.string.sr_archived_empty), style = MuseType.body, color = Muse.textSecondary,
                modifier = Modifier.fillMaxWidth().padding(start = 24.dp, end = 24.dp, top = 16.dp, bottom = 16.dp)) // 与行标题同一条左线：列表 12dp + 行内 12dp
            else -> LazyColumn(Modifier.fillMaxSize().padding(horizontal = 12.dp)) {
                st.retentionDays?.let { days ->
                    item {
                        Text(tr(R.string.sr_archive_retention_fmt, days), style = MuseType.caption,
                            modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp))
                    }
                }
                items(list, key = { it.id }) { s ->
                    Row(
                        Modifier.fillMaxWidth().heightIn(min = 48.dp).clip(RoundedCornerShape(12.dp)).clickable { onOpen(s.id) }.padding(start = 12.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(s.title.ifBlank { tr(R.string.sr_untitled) }, style = MuseType.bodyCompact, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
                        IconButton({ a.restore(s) }) { Icon(FamiliarIcons.unarchive, tr(R.string.sr_restore), Modifier.size(20.dp), tint = Muse.textSecondary) }
                        IconButton({ a.deleting = s }) { Icon(FamiliarIcons.trash, tr(R.string.delete), Modifier.size(20.dp), tint = Muse.textSecondary) }
                    }
                }
                if (st.tail != SessionTail.Done) item { SessionListTail(st.tail, list.size, vm::loadMoreArchived) }
            }
        }
    }
    SessionDialogs(a)
}

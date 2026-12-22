// 产物回收站（Overlay.ArtifactTrash，ART-05）：产物页头部「回收站」图标进入；每行可恢复或彻底删除。
// 数据：trash.list，artifacts.updated 时重拉。版式同 ArchivedScreen。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import kotlinx.serialization.json.JsonObject
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.proto.long
import dev.yoli.pam.net.RpcException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import kotlin.math.ceil
import kotlin.math.max

private fun daysLeft(purgeMs: Long): Int =
    max(0, ceil((purgeMs - System.currentTimeMillis()) / 86400000.0).toInt())

@Composable
fun ArtifactTrashScreen(onBack: () -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val l = rememberLoader { g.client.request("trash.list").objs("items") }
    ReloadOn(l, "artifacts.updated")

    var confirm by remember { mutableStateOf<JsonObject?>(null) }  // 待彻底删除确认
    var busy by remember { mutableStateOf(false) }
    val restoring = remember { mutableStateMapOf<String, Boolean>() }

    fun restore(a: JsonObject) = scope.launch {
        val id = a.str("artifact_id") ?: return@launch
        if (restoring.put(id, true) == true) return@launch
        try {
            g.client.request("trash.restore", jsonOf("artifact_id" to id))
            l.data = l.data?.filterNot { it.str("artifact_id") == id }
            snack.show(tr(R.string.art_restored))
            l.reload()
        } catch (e: CancellationException) { throw e
        } catch (e: Exception) {
            // 同 web Trash：文件不在了 / 已被别处删掉时说清楚，并重拉列表（S30-F3）
            val code = (e as? dev.yoli.pam.net.RpcException)?.code
            snack.show(ErrorText.raw(e) ?: tr(ErrorText.pick(code, R.string.art_restore_failed, mapOf("gone" to R.string.art_restore_gone, "not_found" to R.string.ap_gone))))
            if (code == "gone" || code == "not_found") l.reload()
        } finally { restoring.remove(id) }
    }

    fun purge() = scope.launch {
        if (busy) return@launch
        val a = confirm ?: return@launch
        busy = true
        try {
            g.client.request("artifacts.remove", jsonOf("artifact_id" to a.str("artifact_id")))
            confirm = null; snack.show(tr(R.string.deleted))
            l.reload()
        } catch (e: CancellationException) { throw e
        } catch (e: Exception) { confirm = null; snack.show(tr(R.string.art_purge_failed))
        } finally { busy = false }
    }

    Column(Modifier.fillMaxSize()) {
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 6.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            IconButton(onBack) { Icon(FamiliarIcons.back, tr(R.string.back), tint = Muse.text) }
            Text(
                tr(R.string.art_trash), style = MuseType.pageTitle,
                maxLines = 1, overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f).padding(start = 4.dp).semantics { heading() },
            )
        }

        val list = l.data.orEmpty()
        when {
            l.error != null -> Box(Modifier.weight(1f).fillMaxWidth()) { ErrorState("") { scope.launch { l.reload() } } }
            l.data == null -> SkeletonCards(3)
            list.isEmpty() -> Text(
                tr(R.string.art_trash_empty), style = MuseType.body, color = Muse.textSecondary,
                modifier = Modifier.fillMaxWidth().padding(start = 24.dp, end = 24.dp, top = 16.dp, bottom = 16.dp),
            )
            else -> LazyColumn(Modifier.fillMaxSize().padding(horizontal = 12.dp)) {
                items(list, key = { it.str("artifact_id") ?: "" }) { item ->
                    val enabled = item.str("artifact_id")?.let { restoring[it] != true } ?: false
                    val purgeMs = item.long("purge_after") ?: 0L
                    val days = daysLeft(purgeMs)
                    Row(
                        Modifier.fillMaxWidth().heightIn(min = 48.dp)
                            .clip(RoundedCornerShape(12.dp)).padding(start = 12.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Column(Modifier.weight(1f)) {
                            Text(
                                item.str("title") ?: tr(R.string.sr_untitled),
                                style = MuseType.body, maxLines = 1, overflow = TextOverflow.Ellipsis,
                            )
                            Text(
                                if (days > 0) tr(R.string.art_trash_days_fmt, days) else tr(R.string.art_trash_soon),
                                style = MuseType.caption, color = Muse.textSecondary, maxLines = 1,
                            )
                        }
                        IconButton({ restore(item) }, Modifier.size(44.dp), enabled = enabled) {
                            Icon(FamiliarIcons.unarchive, tr(R.string.art_restore), tint = Muse.textSecondary.copy(alpha = if (enabled) 1f else 0.4f))
                        }
                        IconButton({ confirm = item }, Modifier.size(44.dp), enabled = enabled) {
                            Icon(FamiliarIcons.trash, tr(R.string.delete), tint = Muse.textSecondary.copy(alpha = if (enabled) 1f else 0.4f))
                        }
                    }
                }
            }
        }
    }

    confirm?.let { a ->
        AlertDialog(
            onDismissRequest = { if (!busy) confirm = null },
            title = { Text(tr(R.string.art_purge_title_fmt, a.str("title") ?: ""), style = MuseType.cardTitle) },
            text = { Text(tr(R.string.art_purge_body), style = MuseType.body, color = Muse.textSecondary) },
            confirmButton = { TextButton({ purge() }, enabled = !busy) { Text(tr(R.string.delete), color = Muse.destructive) } },
            dismissButton = { TextButton({ confirm = null }, enabled = !busy) { Text(tr(R.string.cancel)) } },
        )
    }
}

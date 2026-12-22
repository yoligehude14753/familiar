// 产物「重命名」（T-414，DEC-110），同 web lib/artifactRename.ts + components/ArtifactRename.tsx：产物列表菜单和预览页菜单共用；
// 只改标题，文件名和下载名跟着变（artifacts.rename）。预填当前标题并全选，去首尾空白后为空或没变时「保存」置灰；失败保留输入。
package dev.yoli.pam.ui

import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.input.TextFieldValue
import dev.yoli.pam.R
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.tr
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch

object ArtifactRename {
    const val MAX = 80

    /** 去首尾空白、合并连续空白；和 Core 的整理一致 */
    fun clean(s: String): String = s.replace(Regex("\\s+"), " ").trim()

    fun canSave(v: String, current: String): Boolean = clean(v).let { it.isNotEmpty() && it != clean(current) }
}

@Composable
fun ArtifactRenameDialog(id: String, title: String, onDismiss: () -> Unit, onGone: () -> Unit = {}) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var v by remember { mutableStateOf(TextFieldValue(title, TextRange(0, title.length))) }
    var busy by remember { mutableStateOf(false) }
    val focus = remember { FocusRequester() }
    LaunchedEffect(Unit) { focus.requestFocus() }
    val ok = ArtifactRename.canSave(v.text, title) && !busy
    fun save() = scope.launch {
        busy = true
        try {
            g.client.request("artifacts.rename", jsonOf("artifact_id" to id, "title" to ArtifactRename.clean(v.text)))
            snack.show(tr(R.string.renamed)); onDismiss()
        } catch (e: CancellationException) { throw e } catch (e: Exception) {
            if ((e as? RpcException)?.code == "not_found") { snack.show(tr(R.string.ap_gone)); onDismiss(); onGone() } else snack.show(tr(R.string.rename_failed))
        } finally { busy = false }
    }
    AlertDialog(
        onDismissRequest = { if (!busy) onDismiss() },
        title = { Text(tr(R.string.rename), style = MuseType.cardTitle) },
        text = {
            OutlinedTextField(v, { if (it.text.length <= ArtifactRename.MAX) v = it }, readOnly = busy, singleLine = true, textStyle = MuseType.body,
                modifier = Modifier.fillMaxWidth().focusRequester(focus))
        },
        confirmButton = { TextButton({ save() }, enabled = ok) { Text(tr(R.string.save), color = if (ok) Muse.accent else Muse.textTertiary) } },
        dismissButton = { TextButton(onDismiss, enabled = !busy) { Text(tr(R.string.cancel), color = Muse.text) } },
        containerColor = Muse.surface,
    )
}

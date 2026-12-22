// 旁聊管理（sessions-rpc A-03/A-04）：置顶、重命名（对话框）、标未读/已读、归档（Snackbar 撤销）、恢复、删除（确认框）。抽屉长按菜单和已归档页共用。
// 用法：val a = rememberSessionActions(vm)；a.archive(s)…；页面里放一次 SessionDialogs(a)。
// 失败一律显示通用文案（sr_failed），不显示 Core 原始错误串。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.serialization.json.JsonObject

import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.ui.text.input.ImeAction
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
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch

class SessionActions(private val vm: ChatViewModel, private val snack: Snack, private val scope: CoroutineScope) {
    var renaming by mutableStateOf<SessionInfo?>(null)
    var deleting by mutableStateOf<SessionInfo?>(null)

    private fun here(s: SessionInfo) = vm.state.value.let { !it.isMain && it.sessionId == s.id }
    private fun run(method: String, s: SessionInfo, extra: Map<String, Any?> = emptyMap(), ok: () -> Unit = {}) {
        scope.launch { if (vm.manage(method, s.id, extra)) ok() else snack.show(tr(R.string.sr_failed)) }
    }

    fun pin(s: SessionInfo) = run(if (s.pinned) "session.unpin" else "session.pin", s)
    fun toggleUnread(s: SessionInfo) = run(if (s.unread > 0) "chat.mark_seen" else "session.mark_unread", s)
    suspend fun rename(s: SessionInfo, title: String): Boolean {
        val v = title.trim()
        return v.isNotEmpty() && v != s.title && vm.manage("session.rename", s.id, mapOf("title" to v))
    }
    // 还有事在做：Core 先回件数，确认后带 confirmed 重发，归档时一起停下（T-154）。
    // 归档的正是当前旁聊：先回主聊天；撤销后回到这条旁聊（同 web，自定）
    var archiveBusy by mutableStateOf<Pair<SessionInfo, Int>?>(null)
    fun archive(s: SessionInfo, confirmed: Boolean = false) {
        archiveBusy = null
        scope.launch {
            val r = vm.manageResult("session.archive", s.id, if (confirmed) mapOf("confirmed" to true) else emptyMap())
            if (r == null) { snack.show(tr(R.string.sr_failed)); return@launch }
            archiveNeedsConfirm(r)?.let { archiveBusy = s to it; return@launch }
            val was = here(s)
            if (was) vm.openMain()
            val stopped = r.long("stopped") ?: 0L
            snack.show(if (stopped > 0) tr(R.string.sr_archived_stopped_fmt, stopped) else tr(R.string.sr_archived), action = tr(R.string.undo),
                onAction = { run("session.unarchive", s) { if (was) vm.openSession(s.id) } })
        }
    }
    fun restore(s: SessionInfo) = run("session.unarchive", s) { snack.show(tr(R.string.sr_restored)) }
    // 成功后才离开（失败留在原页并提示）；deletingHere 让 sessions.updated(deleted) 不再弹第二条提示
    suspend fun preview(s: SessionInfo) = vm.deletePreview("session.delete_preview", "session_id", s.id)

    fun delete(s: SessionInfo) {
        vm.deletingHere += s.id
        scope.launch {
            if (vm.manage("session.delete", s.id)) {
                if (here(s)) vm.openMain()
                snack.show(tr(R.string.deleted))
            } else snack.show(tr(R.string.sr_failed))
            vm.deletingHere -= s.id
        }
    }
}

/** session.archive 的回包：还有事在做、要先确认时返回件数，已归档返回 null */
fun archiveNeedsConfirm(r: JsonObject): Int? =
    if (r.str("needs_confirm") == "busy") (r.long("busy_count") ?: 1L).toInt().coerceAtLeast(1) else null

@Composable
fun rememberSessionActions(vm: ChatViewModel): SessionActions {
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    return remember(vm, snack) { SessionActions(vm, snack, scope) }
}

/** 菜单项（顺序：置顶、重命名、标未读/已读、归档、删除）：label 与是否危险操作 */
fun sessionMenu(s: SessionInfo, a: SessionActions): List<Triple<String, Boolean, () -> Unit>> = listOf(
    Triple(tr(if (s.pinned) R.string.sr_unpin else R.string.sr_pin), false) { a.pin(s) },
    Triple(tr(R.string.sr_rename), false) { a.renaming = s },
    Triple(tr(if (s.unread > 0) R.string.sr_mark_read else R.string.sr_mark_unread), false) { a.toggleUnread(s) },
    Triple(tr(R.string.sr_archive), false) { a.archive(s) },
    Triple(tr(R.string.delete), true) { a.deleting = s },
)

@Composable
fun SessionDialogs(a: SessionActions) {
    a.renaming?.let { s ->
        var v by remember(s.id) { mutableStateOf(TextFieldValue(s.title, TextRange(0, s.title.length))) }
        var busy by remember(s.id) { mutableStateOf(false) }
        var failed by remember(s.id) { mutableStateOf(false) }
        val scope = rememberCoroutineScope()
        val focus = remember { FocusRequester() }
        val changed = v.text.isNotBlank() && v.text.trim() != s.title
        fun save() {
            if (busy || !changed) return
            busy = true
            failed = false
            scope.launch {
                if (a.rename(s, v.text)) a.renaming = null else failed = true
                busy = false
            }
        }
        LaunchedEffect(s.id) { focus.requestFocus() }
        AlertDialog(
            onDismissRequest = { if (!busy) a.renaming = null },
            title = { Text(tr(R.string.sr_rename_title), style = MuseType.groupTitle) },
            text = {
                OutlinedTextField(v, { if (it.text.length <= 60) { v = it; failed = false } },
                    singleLine = true, readOnly = busy, isError = failed,
                    placeholder = { Text(tr(R.string.sr_name_hint)) },
                    supportingText = if (failed) ({ Text(tr(R.string.sr_failed)) }) else null,
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
                    keyboardActions = KeyboardActions(onDone = { save() }),
                    textStyle = MuseType.body, modifier = Modifier.fillMaxWidth().focusRequester(focus))
            },
            confirmButton = { TextButton({ save() }, enabled = changed && !busy) { Text(tr(R.string.save)) } },
            dismissButton = { TextButton({ a.renaming = null }, enabled = !busy) { Text(tr(R.string.cancel)) } },
            containerColor = Muse.surface,
        )
    }
    a.archiveBusy?.let { (s, n) ->
        AlertDialog(
            onDismissRequest = { a.archiveBusy = null },
            title = { Text(tr(R.string.sr_archive_busy_q)) },
            text = { Text(tr(R.string.sr_archive_busy_body_fmt, n), style = MuseType.body) },
            confirmButton = { TextButton({ a.archive(s, confirmed = true) }) { Text(tr(R.string.sr_archive_busy_ok), color = Muse.destructive) } },
            dismissButton = { TextButton({ a.archiveBusy = null }) { Text(tr(R.string.cancel)) } },
            containerColor = Muse.surface,
        )
    }
    a.deleting?.let { s ->
        val doing by androidx.compose.runtime.produceState(emptyList<String>(), s.id) { value = a.preview(s) }
        AlertDialog(
            onDismissRequest = { a.deleting = null },
            title = { Text(tr(R.string.sr_delete_q)) },
            text = {
                androidx.compose.foundation.layout.Column {
                    Text(tr(R.string.sr_delete_body_fmt, s.title.ifBlank { tr(R.string.sr_untitled) }), style = MuseType.body)
                    DoingLine(doing)
                }
            },
            confirmButton = { TextButton({ a.deleting = null; a.delete(s) }) { Text(tr(R.string.delete), color = Muse.destructive) } },
            dismissButton = { TextButton({ a.deleting = null }) { Text(tr(R.string.cancel)) } },
            containerColor = Muse.surface,
        )
    }
}

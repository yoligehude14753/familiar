package dev.yoli.pam.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.net.CoreClient
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject

// 「交办的事」（T-021，Figma A14–A19 / A38）：输入框上方灰底圆角一块，组头「N 件事在后台做 ^」，每行两行字 + 右边「停止」。
// 没有派出去的事时整块不出。列表规则在 DelegatedLogic

fun delegatedName(it: DelegatedItem): String = listOfNotNull(Delegated.kindRes(it.kind)?.let { r -> tr(r) } ?: it.kind, it.title.ifBlank { null }).joinToString(" · ")

fun delegatedLine(it: DelegatedItem, now: Long): String = listOfNotNull(
    when (val e = Delegated.elapsed(it, now)) {
        null -> null
        is Elapsed.Mins -> if (e.m < 1) tr(R.string.dlg_just_started) else tr(R.string.dlg_mins_fmt, e.m.toInt())
        is Elapsed.Hours -> tr(R.string.dlg_hours_fmt, e.h.toInt(), e.m.toInt())
    },
    tr(Delegated.stateRes(it.state)),
).joinToString(" · ")

@Composable
fun DelegatedBar(client: CoreClient, sessionId: String?, onJump: (String) -> Unit) {
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val openWorkflow = LocalOpenWorkflowRun.current
    val openBrowser = LocalOpenBrowser.current
    var items by remember(sessionId) { mutableStateOf<List<DelegatedItem>>(emptyList()) }
    var tick by remember { mutableLongStateOf(0L) }
    var now by remember { mutableLongStateOf(System.currentTimeMillis()) }
    var open by rememberSaveable { mutableStateOf(true) }
    var stopping by remember { mutableStateOf(setOf<String>()) }
    var view by remember { mutableStateOf<DelegatedItem?>(null) }
    LaunchedEffect(sessionId, tick) {
        runCatching { client.request("chat.delegated", if (sessionId != null) jsonOf("session_id" to sessionId) else jsonOf()) }
            .onSuccess { items = DelegatedItem.list(it) }
        now = System.currentTimeMillis()
    }
    LaunchedEffect(sessionId) { client.events.collect { if (it.event in Delegated.EVENTS) tick++ } }
    LaunchedEffect(items.isNotEmpty()) { // 有在做的事时每 5 秒刷新一次（已做多久、状态，浏览器 / 手机任务的进展没有统一事件）
        while (items.isNotEmpty()) { delay(Delegated.POLL_MS); tick++ }
    }
    if (items.isEmpty()) return
    fun stop(x: DelegatedItem) {
        stopping = stopping + x.id
        scope.launch {
            try { client.request("runs.stop", jsonOf("kind" to x.kind, "key" to x.key)); items = items.filter { it.id != x.id } }
            catch (e: CancellationException) { throw e } catch (e: Exception) { snack.show(userMessage(e)) }
            finally { stopping = stopping - x.id; tick++ }
        }
    }
    fun show(x: DelegatedItem) {
        when {
            Delegated.opensInline(x.kind) -> view = x
            x.kind == "workflow" && x.runId != null -> openWorkflow(x.runId)
            x.kind == "browser" && x.taskId != null -> openBrowser(x.taskId, false)
            x.kind == "phone" && x.messageId != null -> onJump(x.messageId)
        }
    }
    val head = if (items.size == 1) tr(R.string.dlg_head_one) else tr(R.string.dlg_head_fmt, items.size)
    Column(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp).clip(RoundedCornerShape(14.dp)).background(Muse.fill)
        .semantics { contentDescription = tr(R.string.dlg_title) }.padding(4.dp)) {
        Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).clickable { open = !open }.padding(horizontal = 10.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically) {
            Text(head, style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.weight(1f))
            Icon(FamiliarIcons.chev, null, Modifier.size(14.dp).rotate(if (open) 90f else -90f), tint = Muse.textTertiary)
        }
        if (open) Column(Modifier.heightIn(max = 240.dp).verticalScroll(rememberScrollState())) {
            items.forEach { x ->
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f).clip(RoundedCornerShape(10.dp)).clickable { show(x) }.padding(horizontal = 10.dp, vertical = 6.dp),
                        verticalArrangement = Arrangement.spacedBy(1.dp)) {
                        Text(delegatedName(x), style = MuseType.body, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        Text(delegatedLine(x, now), style = MuseType.caption, color = Muse.textTertiary, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    }
                    val busy = x.id in stopping
                    TextButton({ stop(x) }, enabled = !busy) {
                        Text(tr(if (busy) R.string.dlg_stopping else R.string.dlg_stop), style = MuseType.caption, color = Muse.textSecondary)
                    }
                }
            }
        }
    }
    view?.let { DelegatedSheet(client, it) { view = null } }
}

/** 只读看一件事做到哪了：子任务的对话（每步一句 + 正文），后台命令最后的输出 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun DelegatedSheet(client: CoreClient, item: DelegatedItem, onDismiss: () -> Unit) {
    var data by remember(item.id) { mutableStateOf<JsonObject?>(null) }
    var err by remember(item.id) { mutableStateOf<String?>(null) }
    var tick by remember { mutableLongStateOf(0L) }
    LaunchedEffect(item.id, tick) {
        runCatching { client.request("chat.delegated.view", jsonOf("kind" to item.kind, "key" to item.key)) }
            .onSuccess { data = it; err = null }.onFailure { if (it is CancellationException) throw it; err = userMessage(it) }
    }
    LaunchedEffect(item.id) { client.events.collect { if (it.event == "subagents.updated" || it.event == "agent.status" || it.event == "tasks.updated") tick++ } }
    LaunchedEffect(item.id) { while (true) { delay(Delegated.sheetPollMs(item.kind)); tick++ } } // 后台命令 / 年报进展定时重拉
    ModalBottomSheet(onDismissRequest = onDismiss, containerColor = Muse.surface) {
        Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).padding(horizontal = 20.dp).padding(bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Text(delegatedName(item), style = MuseType.cardTitle)
            val d = data
            when {
                d == null -> Text(err ?: tr(R.string.dlg_loading), style = MuseType.caption, color = Muse.textSecondary)
                d.str("kind") == "command" || d.str("kind") == "annual_report" -> Text(d.str("output")?.ifBlank { null } ?: tr(R.string.dlg_no_output),
                    style = MuseType.caption.copy(fontFamily = FontFamily.Monospace), color = Muse.text)
                else -> {
                    val replies = d.objs("messages").filter { it.str("role") == "assistant" }
                    if (replies.isEmpty()) Text(tr(R.string.dlg_no_progress), style = MuseType.caption, color = Muse.textSecondary)
                    replies.forEach { m ->
                        Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                            m.objs("tools").mapNotNull { it.str("label") }.forEach { Text(it, style = MuseType.caption, color = Muse.textSecondary) }
                            m.str("text")?.ifBlank { null }?.let { Text(it, style = MuseType.body) }
                        }
                    }
                }
            }
        }
    }
}

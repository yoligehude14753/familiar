// 云浏览器「选文件卡」（N11）：Familiar 操作时网页弹出文件选择框，专家调 ask_files 后记录的 file_chooser 带 agent_initiated 和 card。
// 说明、每个选项、不传的字全部来自 card，这里没有任何固定文字（也不新增 strings.xml）；没有 label 的选项不画。
// 产物 / 传过的文件：browser_task.file_candidates 出列表；本设备：系统选择器 + 分块续传（Uploads.resumable）；选好调 browser.set_upload_files，
// Core 把这次点击交主模型，文件由主模型交给网页，记录里的 file_chooser 变 null、卡随之收起。纯逻辑见 FileCardView，BrowserFileCardTest 直接测。
package dev.yoli.pam.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.net.AuthApi
import dev.yoli.pam.net.Uploads
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject

/** 卡上的一个选项 */
data class FileOption(val source: String, val label: String)

/** 候选文件一项（browser_task.file_candidates） */
data class FileCandidate(val kind: String, val id: String, val name: String, val size: Long)

/** 选好的文件：upload 带 file_id，artifact 带 artifact_id */
data class PickedFile(val kind: String, val id: String)

data class FileCardView(val text: String, val options: List<FileOption>, val cancel: String?, val multiple: Boolean, val accept: String) {
    companion object {
        val SOURCES = listOf("artifact", "upload", "device")

        /** 记录里的 file_chooser → 卡；不是 Familiar 操作时出的卡、或没有说明文字就是 null；没有 label 或来源不认识的选项丢掉 */
        fun of(fc: JsonObject?): FileCardView? {
            if (fc == null || fc.bool("agent_initiated") != true) return null
            val card = fc.obj("card") ?: return null
            val text = card.str("text")?.takeIf { it.isNotBlank() } ?: return null
            val options = (card["options"] as? kotlinx.serialization.json.JsonArray)?.mapNotNull { (it as? JsonObject) }.orEmpty()
                .mapNotNull { o -> val s = o.str("source"); val l = o.str("label")?.takeIf { it.isNotBlank() }; if (s in SOURCES && l != null) FileOption(s!!, l) else null }
            val cancel = card.obj("cancel")?.str("label")?.takeIf { it.isNotBlank() }
            return FileCardView(text, options, cancel, fc.bool("multiple") == true, fc.str("accept") ?: "")
        }

        fun candidates(r: JsonObject): List<FileCandidate> = r.objs("items").mapNotNull { o ->
            val k = o.str("kind"); val id = o.str("id"); val n = o.str("name")
            if ((k == "artifact" || k == "upload") && id != null && n != null) FileCandidate(k, id, n, o.long("size") ?: 0L) else null
        }

        fun nextCursor(r: JsonObject): String? = r.str("next_cursor")?.takeIf { it.isNotEmpty() }

        fun pick(c: FileCandidate) = PickedFile(c.kind, c.id)

        /** browser.set_upload_files 的参数；files 为空 = 点「不传」，不带 source */
        fun pickArgs(taskId: String, source: String?, files: List<PickedFile>): JsonObject = jsonOf(
            "browser_task_id" to taskId,
            "files" to files.map { f -> if (f.kind == "upload") jsonOf("kind" to "upload", "file_id" to f.id) else jsonOf("kind" to "artifact", "artifact_id" to f.id) },
            *(if (files.isNotEmpty() && source != null) arrayOf("source" to source) else emptyArray()),
        )

        fun candidateArgs(taskId: String, source: String, cursor: String?): JsonObject =
            jsonOf("browser_task_id" to taskId, "source" to source, "limit" to 30, *(if (!cursor.isNullOrEmpty()) arrayOf("cursor" to cursor) else emptyArray()))
    }
}

private data class Listing(val source: String, val items: List<FileCandidate>, val next: String?, val picked: List<FileCandidate>, val loading: Boolean)

/** 任务卡上的选文件一段：没有 card 就不画 */
@Composable
fun BrowserFileCard(t: BrowserTask) {
    val v = FileCardView.of(t.fileChooser) ?: return
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var list by remember(t.id) { mutableStateOf<Listing?>(null) }
    var busy by remember(t.id) { mutableStateOf(false) }
    var progress by remember(t.id) { mutableStateOf<Float?>(null) }
    var failedFiles by remember(t.id) { mutableStateOf<List<PendingFile>?>(null) }

    fun submit(source: String?, files: List<PickedFile>) {
        busy = true
        g.scope.launch { // 卡片随任务状态收起时 composition 的协程会被取消，请求发出去却不知结果；提交用应用级 scope
            runCatching { g.client.request("browser.set_upload_files", FileCardView.pickArgs(t.id, source, files)) }
                .onSuccess { list = null; failedFiles = null }
                .onFailure { snack.show(tr(R.string.br_error)) }
            busy = false
        }
    }
    fun load(source: String, cursor: String? = null, keep: List<FileCandidate> = emptyList()) {
        val had = list?.takeIf { it.source == source && cursor != null }?.items.orEmpty()
        list = Listing(source, had, null, keep, true)
        scope.launch {
            runCatching { g.client.request("browser_task.file_candidates", FileCardView.candidateArgs(t.id, source, cursor)) }
                .onSuccess { r -> list = list?.takeIf { it.source == source }?.copy(items = had + FileCardView.candidates(r), next = FileCardView.nextCursor(r), loading = false) }
                .onFailure { list = null; snack.show(tr(R.string.br_error)) }
        }
    }
    fun sendDevice(files: List<PendingFile>) {
        busy = true; progress = 0f
        g.scope.launch(Dispatchers.IO) {
            val s = g.store.session()
            if (s == null) { failedFiles = files; progress = null; busy = false; return@launch }
            val total = files.sumOf { it.size.coerceAtLeast(0) }.coerceAtLeast(1).toFloat()
            var before = 0L
            for (p in files) {
                if (p.fileId == null) {
                    val r = runCatching {
                        Uploads.resumable(g, p.uri, p.name, p.size, p.mime, "file", s.accessToken, AuthApi.bulkBases(s.coreUrl, p.size), p.uploadId,
                            onUploadId = { p.uploadId = it }, onProgress = { f -> progress = (before + p.size.coerceAtLeast(0) * f) / total })
                    }
                    r.exceptionOrNull()?.let { e ->
                        if (e is Uploads.ResumableFailed) p.uploadId = e.uploadId
                        snack.show(Uploads.failText(e))
                        failedFiles = if (e is Uploads.TooLargeErr || e is Uploads.DiskFullErr) null else files; progress = null; busy = false; return@launch
                    }
                    p.fileId = r.getOrNull()?.fileId ?: run { failedFiles = files; progress = null; busy = false; return@launch }
                }
                before += p.size.coerceAtLeast(0)
            }
            progress = null; busy = false
            submit("device", files.mapNotNull { f -> f.fileId?.let { PickedFile("upload", it) } })
        }
    }
    // 卡片上的「从设备选」：文档选择器为主，没响应自动降级；都不通弹「系统文件选择器没响应」（ui/PickResilience.kt）
    val device = rememberPicker(
        imageOnly = false, multiple = true, mime = arrayOf(v.accept.takeIf { it.contains('/') } ?: "*/*"),
        onPicked = { uris -> if (uris.isNotEmpty()) sendDevice((if (v.multiple) uris else uris.take(1)).map { pendingOf(g, it) }) },
        onNotice = { n -> n.show(snack) },
    )

    Column(Modifier.fillMaxWidth().padding(top = 10.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text(v.text, style = MuseType.body)
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            v.options.forEach { o ->
                Pill(o.label, {
                    if (busy) return@Pill
                    when {
                        o.source == "device" -> failedFiles?.let { sendDevice(it) } ?: device.launch()
                        list?.source == o.source -> list = null
                        else -> load(o.source)
                    }
                }, kind = if (list?.source == o.source) PillKind.Primary else PillKind.Secondary, enabled = !busy || failedFiles != null, compact = true)
            }
            v.cancel?.let { c -> Pill(c, { failedFiles = null; submit(null, emptyList()) }, enabled = !busy || failedFiles != null, compact = true) }
        }
        progress?.let { androidx.compose.material3.LinearProgressIndicator(progress = { it }, modifier = Modifier.fillMaxWidth()) }
        list?.let { l ->
            l.items.forEach { c ->
                Text(c.name, style = MuseType.body, maxLines = 1, overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.fillMaxWidth().clickable(enabled = !busy) {
                        if (!v.multiple) submit(l.source, listOf(FileCardView.pick(c)))
                        else list = l.copy(picked = if (l.picked.any { it.id == c.id }) l.picked.filter { it.id != c.id } else l.picked + c)
                    }.padding(vertical = 6.dp))
            }
            val label = v.options.firstOrNull { it.source == l.source }?.label
            if (v.multiple && l.picked.isNotEmpty() && label != null) Pill(label, { submit(l.source, l.picked.map(FileCardView::pick)) }, kind = PillKind.Primary, enabled = !busy, compact = true)
            if (l.next != null && label != null) Pill(label, { load(l.source, l.next, l.picked) }, enabled = !l.loading, compact = true)
        }
    }
}

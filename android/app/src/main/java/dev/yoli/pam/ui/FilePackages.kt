// 各种文件包（media-file-packages，与 web components/FileCard.tsx、ArchiveList.tsx 同一套规则）：
// 类型分组与图标（MF-02：统一米色底与线性图标，颜色 Muse.file*）、下载状态行（MF-11：进度 / 失败原因 · 重试）、
// 文件动作（MF-12：保存到“下载”后 snackbar 带“打开”、分享、用其他应用打开、计量网络下 >200 MB 先问）、音频播放条（MF-07，同一时间只播一条）、
// 用户附件文件卡（MF-10）、压缩包内容列表（MF-04，预览页 PMode.Archive 用）。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import android.content.Intent
import android.media.MediaPlayer
import android.net.ConnectivityManager
import android.net.Uri
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.Slider
import androidx.compose.material3.SliderDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Shape
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.yoli.pam.Graph
import dev.yoli.pam.net.AuthApi
import dev.yoli.pam.net.FileTransfer
import dev.yoli.pam.net.FileTransfer.Progress
import dev.yoli.pam.net.FileTransfer.Reason
import dev.yoli.pam.net.Uploads
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonObject
import java.io.File

// ---------- 类型分组与图标（MF-02） ----------

private val GROUP_EXT: List<Pair<String, Set<String>>> = listOf(
    "pdf" to setOf("pdf"),
    "doc" to setOf("docx", "doc", "rtf", "odt", "pages", "md", "markdown", "txt", "epub"),
    "slides" to setOf("pptx", "ppt", "key", "odp"),
    "sheet" to setOf("xlsx", "xls", "csv", "tsv", "ods", "numbers"),
    "web" to setOf("html", "htm", "site"),
    "image" to setOf("png", "jpg", "jpeg", "gif", "webp", "svg", "bmp", "avif", "heic", "heif", "tif", "tiff"),
    "audio" to setOf("mp3", "m4a", "wav", "ogg", "oga", "aac", "flac", "opus"),
    "video" to setOf("mp4", "mov", "m4v", "webm", "mkv", "avi", "3gp"),
    "archive" to setOf("zip", "rar", "7z", "tar", "gz", "tgz", "bz2", "xz"),
)
private val GROUPS = setOf("pdf", "doc", "slides", "sheet", "web", "image", "audio", "video", "code", "archive", "file")

/** 与 Core type_of 同名；没给 type 时按后缀推 */
fun fileGroup(ext: String, type: String = ""): String {
    if (type in GROUPS && type != "file") return type
    GROUP_EXT.firstOrNull { ext in it.second }?.let { return it.first }
    return if (CodeHl.isCode(ext) || ext == "json" || ext == "log") "code" else "file"
}

fun fileGroupIcon(g: String) = when (g) {
    "pdf" -> FamiliarIcons.pdf; "slides" -> FamiliarIcons.slides; "sheet" -> FamiliarIcons.table; "web" -> FamiliarIcons.globe; "image" -> FamiliarIcons.image
    "audio" -> FamiliarIcons.audio; "video" -> FamiliarIcons.video; "code" -> FamiliarIcons.code; "archive" -> FamiliarIcons.zipfile; else -> FamiliarIcons.file
}

/** 列表、网格、预览和聊天共享文件图标。小尺寸压缩包成员仍保留类型图形。 */
@Composable
fun FileBadge(ext: String, type: String = "", height: Int = 36) {
    val shape = RoundedCornerShape(minOf(10, height / 4 + 1).dp)
    Box(Modifier.size(height.dp).clip(shape).background(Muse.fileBg).border(1.dp, Muse.fileBorder, shape),
        contentAlignment = Alignment.Center) {
        val icon = when { height >= 48 -> 24; height >= 32 -> 20; else -> 14 }
        Icon(fileGroupIcon(fileGroup(ext, type)), null, tint = Muse.fileInk, modifier = Modifier.size(icon.dp))
    }
}

/** 产物卡第一行（MF-01）：文档标题；为空或只是文件名去后缀（Core 默认标题）时用文件名 */
fun fileTitle(i: FileTransfer.Info): String {
    val t = i.title.trim()
    val norm = { s: String -> s.replace(Regex("[-_\\s]+"), " ").trim().lowercase() }
    return if (t.isEmpty() || t == i.name || norm(t) == norm(i.name.substringBeforeLast('.'))) i.name else t
}

/** 产物卡第二行：只写类型（网页写“网页”，jpeg 写 JPG，其余大写后缀，AP-51） */
fun cardType(i: FileTransfer.Info): String = when {
    i.isSite || i.ext == "html" || i.ext == "htm" -> tr(R.string.fc_type_site)
    i.ext == "jpeg" -> "JPG"
    else -> i.ext.uppercase().ifBlank { tr(R.string.kind_file) }
}

// ---------- 下载状态与失败文案（MF-11） ----------

fun failText(r: Reason, code: String? = null): String = when (r) {
    Reason.Auth, Reason.Network -> tr(R.string.fc_fail_network)
    // 403（AuthZ）：说清是哪件事不归你做（码 → 一句话），不是「网络不通」
    Reason.Denied -> authzText(code)
    Reason.Gone -> tr(R.string.fc_fail_gone)
    Reason.Size -> tr(R.string.fc_fail_size)
    Reason.Other -> tr(R.string.fc_fail_other)
}

/** 第二行：下载中细进度条 + “正在下载 n%”；失败红字原因 + “重试”（点整张卡重试；文件没了不给重试）；否则 normal */
@Composable
fun FileStatus(key: String, normal: String) {
    when (val p = FileTransfer.state.collectAsState().value[key]) {
        is Progress.Running -> Column(Modifier.padding(top = 4.dp, end = 10.dp)) {
            if (p.percent > 0) LinearProgressIndicator(progress = { p.percent / 100f }, modifier = Modifier.fillMaxWidth(), color = Muse.accent)
            else LinearProgressIndicator(Modifier.fillMaxWidth(), color = Muse.accent)
            Text(if (p.percent > 0) tr(R.string.fc_downloading_fmt, p.percent) else tr(R.string.fc_downloading), style = MuseType.caption,
                color = Muse.textSecondary, modifier = Modifier.padding(top = 4.dp))
        }
        // 403（Denied）不给「重试」：重试还是同一个结果，权限不是点一下就能有的（同 Gone）
        is Progress.Failed -> Text(failText(p.reason, p.code) + if (p.reason == Reason.Gone || p.reason == Reason.Denied) "" else " · " + tr(R.string.fc_retry),
            style = MuseType.caption, color = Muse.destructive, maxLines = 2)
        null -> Text(normal, style = MuseType.caption, color = Muse.textSecondary, maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}

// ---------- 文件动作（MF-12） ----------

private const val BIG = 200L * 1024 * 1024

/** 保存 / 分享 / 用其他应用打开；下载失败 auth 静默重试一次，其余由卡片第二行显示（不再弹“网络不通”）。
 *  计量网络（流量）下 >200 MB 先问（confirm 不为空时由调用方画对话框） */
class FileActions(private val g: Graph, private val ctx: android.content.Context, private val snack: Snack, val info: FileTransfer.Info) {
    var confirm by mutableStateOf<(() -> Unit)?>(null)

    fun fetch(onFailure: (() -> Unit)? = null, then: (File) -> Unit) {
        val go = { runSafely(onFailure) { run(then, false, onFailure) } }
        val cm = ctx.getSystemService(ConnectivityManager::class.java)
        if (FileTransfer.cached(ctx, info) == null && info.size > BIG && cm?.isActiveNetworkMetered == true) confirm = go else go()
    }

    private fun run(then: (File) -> Unit, retried: Boolean, onFailure: (() -> Unit)?) {
        FileTransfer.fetch(g, info,
            onError = { r ->
                // 401（Auth）才静默重试一次（免登录会自动换令牌）；403（Denied）重试没有意义，提示已由 FileTransfer 就地弹出
                if (r == Reason.Auth && !retried) runSafely(onFailure) { run(then, true, onFailure) }
                else onFailure?.invoke()
            },
            // 回调是在 FileTransfer 的 Main 上跑的（g.scope 里）：抛出去没人接，直接打穿 main。一律在这里收口
            onDone = { f -> runSafely(onFailure) { then(f) } })
    }

    /**
     * 文件动作的统一兜底：**任何异常都不许穿过 Compose 的 scope / g.scope 打穿 main**。
     * 切主机、切网、清缓存重登的那一拍，隧道 / 单飞里的 request 会抛 RpcException（CoreClient.requestOnce），
     * 而这一层的回调正是 UI 协程（以前没人接 = FATAL EXCEPTION main）。
     * 这里不静默：落成既有的那一行「下载失败」文案（fc_fail_other），用户看得见，点一下卡片就是重试。
     */
    private fun runSafely(onFailure: (() -> Unit)? = null, block: () -> Unit) {
        try {
            block()
        } catch (e: kotlinx.coroutines.CancellationException) {
            throw e // 离开页面 / 取消：取消要能穿透，不能当失败吞掉
        } catch (e: Throwable) {
            dev.yoli.pam.diag.AppLog.w("File", "文件动作失败（${info.name}）：${e.javaClass.simpleName} ${e.message}")
            snack.show(failText(Reason.Other))
            onFailure?.invoke()
        }
    }

    fun share(f: File) = runSafely { FileTransfer.share(ctx, f, info.mime, tr(R.string.fc_share_title)) }

    // ACTION_VIEW 只能确认交接失败，外部应用是否展示了文件不可见。
    fun openFromCard(onFailure: () -> Unit) = fetch(onFailure) { openExternal(it, onFailure) }

    fun openExternal(f: File, onFailure: (() -> Unit)? = null) {
        runSafely(onFailure) {
            if (!FileTransfer.open(ctx, f, info.mime)) {
                snack.show(tr(R.string.fc_no_app_fmt, info.ext.uppercase()), tr(R.string.fc_share)) { share(f) }
                onFailure?.invoke()
            }
        }
    }

    /** 存进“下载”，snackbar“已保存到“下载”：{名}”带“打开”（ACTION_VIEW 刚存的 MediaStore uri） */
    fun save(f: File) = g.scope.launch {
        val r = runCatching { FileTransfer.saveToDownloadsUri(g.app, f, info.mime) }
        withContext(Dispatchers.Main) {
            r.onSuccess { (name, uri) ->
                snack.show(tr(R.string.fc_saved_fmt, name), tr(R.string.open)) {
                    runCatching { ctx.startActivity(Intent(Intent.ACTION_VIEW).setDataAndType(uri, info.mime).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)) }
                        .onFailure { snack.show(tr(R.string.fc_no_app_fmt, info.ext.uppercase())) }
                }
            }.onFailure { snack.show(tr(R.string.fc_save_failed)) }
        }
    }

    /** 复制全文（文本类附件）：下载后读成文本 */
    fun copyAll() = fetch { f ->
        g.scope.launch {
            // 这里也是 g.scope 里的协程：读文件 / 剪贴板炸了不能变成进程级崩溃，落成既有的「没复制上」一句
            try {
                val s = withContext(Dispatchers.IO) { runCatching { f.readText() }.getOrNull() }
                withContext(Dispatchers.Main) {
                    if (s != null && runCatching { copyText(ctx, s) }.isSuccess) snack.show(tr(R.string.copied_short)) else snack.show(tr(R.string.copy_failed))
                }
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (e: Throwable) {
                dev.yoli.pam.diag.AppLog.w("File", "复制全文失败（${info.name}）：${e.javaClass.simpleName} ${e.message}")
                withContext(Dispatchers.Main) { snack.show(tr(R.string.copy_failed)) }
            }
        }
    }
}

@Composable
fun rememberFileActions(info: FileTransfer.Info): FileActions {
    val g = LocalGraph.current
    val ctx = LocalContext.current
    val snack = LocalSnack.current
    val a = remember(info) { FileActions(g, ctx, snack, info) }
    a.confirm?.let { go ->
        AlertDialog(onDismissRequest = { a.confirm = null },
            text = { Text(tr(R.string.fc_metered_fmt, fmtSize(info.size)), style = MuseType.body) },
            confirmButton = { TextButton({ a.confirm = null; go() }) { Text(tr(R.string.fc_download), color = Muse.accent) } },
            dismissButton = { TextButton({ a.confirm = null }) { Text(tr(R.string.cancel), color = Muse.text) } },
            containerColor = Muse.surface)
    }
    return a
}

/** ⋯ 菜单（附件、压缩包成员、文件卡共用的后半段）：保存到“下载” / 分享 / 用其他应用打开 / 复制全文（文本类）；Muse 菜单项未取证，沿用现有顺序 */
@Composable
fun FileMenuItems(a: FileActions, close: () -> Unit, text: Boolean = false, onOpenFailure: (() -> Unit)? = null) {
    DropdownMenuItem({ Text(tr(R.string.fc_save_downloads), style = MuseType.body) }, { close(); a.fetch { a.save(it) } })
    DropdownMenuItem({ Text(tr(R.string.fc_share), style = MuseType.body) }, { close(); a.fetch { a.share(it) } })
    DropdownMenuItem({ Text(tr(R.string.fc_open_with), style = MuseType.body) }, { close(); a.openFromCard { onOpenFailure?.invoke() } })
    if (text) DropdownMenuItem({ Text(tr(R.string.ap_copy_all), style = MuseType.body) }, { close(); a.copyAll() })
}

/** ⋯ 菜单顶部一行灰字（不可点）：类型 · 大小 · 页数 + 简述（MF-01） */
@Composable
fun FileMenuHeading(text: String) {
    if (text.isNotBlank()) Text(text, style = MuseType.caption, color = Muse.textTertiary, maxLines = 2, overflow = TextOverflow.Ellipsis,
        modifier = Modifier.widthIn(max = 260.dp).padding(horizontal = 16.dp, vertical = 8.dp))
}
// ---------- 音频播放条（MF-07） ----------

/** 同一时间只播一条：开始播另一条时前一条停掉；MediaPlayer 带 Authorization 直接流式播，不先整份下载（U-10 未在 Cloudflare 入口实测） */
internal object AudioOne {
    var player: MediaPlayer? = null
    /** prepareAsync 回调前读 duration / currentPosition / isPlaying 会触发 Error(-38)，只在 prepared 后碰播放器 */
    var prepared by mutableStateOf(false)
    var paused by mutableStateOf(false)
    val playing = MutableStateFlow<String?>(null)
    // 同一文件可能出现在多张卡里。回执跟随发起播放的卡，只消费一次。
    var pendingOpen: ((Boolean) -> Unit)? = null
    fun reportOpen(ok: Boolean) {
        val notify = pendingOpen ?: return
        pendingOpen = null
        notify(ok)
    }
    fun stop() { runCatching { player?.release() }; player = null; pendingOpen = null; prepared = false; paused = false; playing.value = null }
}

internal fun fmtTime(ms: Int): String { val s = (ms / 1000).coerceAtLeast(0); return "%d:%02d".format(s / 60, s % 60) }

@Composable
fun AudioBar(info: FileTransfer.Info, name: String, onOpenResult: ((Boolean) -> Unit)? = null) {
    val g = LocalGraph.current
    val ctx = LocalContext.current
    val playing by AudioOne.playing.collectAsState()
    val on = playing == info.artifactId
    var pos by remember { mutableIntStateOf(0) }
    var dur by remember { mutableIntStateOf(0) }
    var err by remember { mutableStateOf(false) }
    var drag by remember { mutableFloatStateOf(-1f) }
    LaunchedEffect(on) {
        while (on) {
            AudioOne.player?.takeIf { AudioOne.prepared }?.let { player ->
                runCatching {
                    pos = player.currentPosition
                    dur = player.duration.coerceAtLeast(0)
                    if (pos > 0 && player.isPlaying) AudioOne.reportOpen(true)
                }
            }
            delay(250)
        }
    }
    DisposableEffect(info.artifactId) { onDispose { if (AudioOne.playing.value == info.artifactId) AudioOne.stop() } }
    fun play() {
        val s = g.store.session() ?: run { err = true; onOpenResult?.invoke(false); return }
        AudioOne.stop(); OneVideo.stopAll()
        if (!AuthApi.sendsTokenTo(s.coreUrl, info.url)) { err = true; onOpenResult?.invoke(false); return }
        val base = if (info.url.startsWith("http")) "" else AuthApi.httpBase(s.coreUrl)
        val url = base + withInline(info.url)
        val mp = MediaPlayer()
        AudioOne.player = mp
        AudioOne.pendingOpen = onOpenResult
        AudioOne.playing.value = info.artifactId
        fun failed() {
            if (AudioOne.player !== mp) return
            AudioOne.reportOpen(false)
            AudioOne.stop()
            err = true
        }
        runCatching {
            mp.setDataSource(ctx, Uri.parse(url), mapOf("Authorization" to "Bearer ${s.accessToken}"))
            mp.setOnPreparedListener {
                if (AudioOne.player === it) {
                    try { it.start(); AudioOne.prepared = true; dur = it.duration.coerceAtLeast(0) }
                    catch (_: IllegalStateException) { failed() }
                }
            }
            mp.setOnCompletionListener { if (AudioOne.player === it) { AudioOne.reportOpen(true); AudioOne.stop(); pos = 0 } }
            mp.setOnErrorListener { _, _, _ -> failed(); true }
            mp.prepareAsync()
        }.onFailure { failed() }
    }
    if (err) {
        Text(tr(R.string.fc_play_failed), style = MuseType.caption, color = Muse.destructive,
            modifier = Modifier.padding(top = 6.dp).clickable(role = Role.Button) { err = false; play() }.padding(vertical = 13.dp))
        return
    }
    Row(Modifier.fillMaxWidth().padding(top = 6.dp, end = 10.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        val showPause = on && !AudioOne.paused
        val desc = if (showPause) tr(R.string.fc_pause) else tr(R.string.fc_play_fmt, name)
        Box(Modifier.size(44.dp).clip(CircleShape).background(Muse.fill).clickable(enabled = !on || AudioOne.prepared, role = Role.Button, onClickLabel = desc) {
            val p = AudioOne.player?.takeIf { AudioOne.prepared }
            when {
                !on -> play()
                p == null -> {}
                p.isPlaying -> { p.pause(); AudioOne.paused = true }
                else -> { p.start(); AudioOne.paused = false }
            }
        }.semantics { contentDescription = desc }, contentAlignment = Alignment.Center) {
            Icon(if (showPause) FamiliarIcons.pause else FamiliarIcons.play, null, tint = Muse.text, modifier = Modifier.size(16.dp))
        }
        Slider(value = if (drag >= 0) drag else pos.toFloat(), onValueChange = { drag = it }, onValueChangeFinished = {
            AudioOne.player?.takeIf { on && AudioOne.prepared }?.seekTo(drag.toInt()); pos = drag.toInt(); drag = -1f
        }, valueRange = 0f..(dur.coerceAtLeast(1)).toFloat(), enabled = on && AudioOne.prepared && dur > 0, modifier = Modifier.weight(1f),
            colors = SliderDefaults.colors(thumbColor = Muse.accent, activeTrackColor = Muse.accent))
        Text(if (dur > 0) "${fmtTime(pos)} / ${fmtTime(dur)}" else fmtTime(pos), style = MuseType.caption, color = Muse.textSecondary)
    }
}

// ---------- 用户附件文件卡（MF-10） ----------

/** 附件拼成 FileTransfer.Info：键是 file_id；Core 给了 type / pages / preview_url 等就带上 */
fun attachmentInfo(a: Uploads.Attachment): FileTransfer.Info {
    val r = a.raw
    val base = UploadSeed.info(a.fileId, a.name, a.mime, a.size, a.url)
    return base.copy(pages = r?.long("pages"), pageUnit = r?.str("page_unit"), files = r?.long("files"), mtime = r?.long("mtime") ?: 0,
        previewUrl = r?.str("preview_url") ?: base.previewUrl, thumbUrl = r?.str("thumb_url"), type = r?.str("type") ?: "")
}

/** 用户气泡里的文件附件：紧凑卡（无缩略图），第二行“类型 · 大小 · 页数”或下载状态，⋯ 保存 / 分享 / 用其他应用打开 / 复制全文 */
@Composable
fun AttachmentFile(att: Uploads.Attachment, shape: Shape) {
    val info = remember(att) { attachmentInfo(att) }
    val acts = rememberFileActions(info)
    val openUpload = LocalOpenUpload.current
    val inApp = remember(info) { uploadOpensInPreview(info) }
    val running = FileTransfer.state.collectAsState().value[FileTransfer.keyOf(info)] is Progress.Running
    var menu by remember { mutableStateOf(false) }
    val g = fileGroup(info.ext, info.type)
    Column(Modifier.widthIn(max = 280.dp).clip(shape).background(Muse.elevated)
        .clickable(enabled = !running, onClickLabel = if (inApp) tr(R.string.preview) else tr(R.string.open)) {
            if (inApp) { UploadSeed.put(info); openUpload(info.artifactId) } else acts.fetch { acts.openExternal(it) }
        }.padding(start = 12.dp, top = 8.dp, bottom = 8.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            FileBadge(info.ext, info.type)
            Column(Modifier.padding(start = 10.dp).weight(1f, fill = false).widthIn(min = 120.dp)) {
                Text(att.name, style = MuseType.cardTitle, maxLines = 1, overflow = TextOverflow.Ellipsis)
                FileStatus(info.artifactId, fileMeta(info))
            }
            Box {
                IconButton({ menu = true }, Modifier.semantics { contentDescription = tr(R.string.fc_more) }) { Icon(FamiliarIcons.more, null, tint = Muse.textSecondary) }
                DropdownMenu(menu, { menu = false }, containerColor = Muse.elevated, shape = RoundedCornerShape(16.dp)) {
                    if (inApp) DropdownMenuItem({ Text(tr(R.string.preview), style = MuseType.body) }, { menu = false; UploadSeed.put(info); openUpload(info.artifactId) })
                    FileMenuItems(acts, { menu = false }, text = g in setOf("doc", "code") && info.ext !in setOf("docx", "doc", "rtf", "odt", "pages", "epub"))
                }
            }
        }
        if (g == "audio") AudioBar(info, att.name)
    }
}

// ---------- 压缩包内容列表（MF-04） ----------

private data class Entry(val path: String, val size: Long, val csize: Long, val dir: Boolean, val encrypted: Boolean, val unsafe: Boolean, val ext: String)
private data class Row0(val path: String, val name: String, val depth: Int, val dir: Boolean, val e: Entry?)
private const val MAX_MEMBER = 200L * 1024 * 1024
// 与 Core archive.py 同一口径：解压后 >1 MiB 且压缩比 >100 的成员 /member 回 413，先灰显
private fun tooBig(e: Entry) = e.size > MAX_MEMBER || (e.size > (1L shl 20) && e.size > 100L * maxOf(e.csize, 1L))
private val ARCHIVE_EXT = setOf("zip", "rar", "7z", "tar", "gz", "tgz", "bz2", "xz")

private fun rowsOf(list: List<Entry>): List<Row0> {
    val dirs = sortedSetOf<String>(); val files = mutableMapOf<String, Entry>()
    for (e in list) {
        val parts = e.path.split('/').filter { it.isNotEmpty() }
        for (i in 1 until parts.size) dirs += parts.take(i).joinToString("/")
        if (e.dir) dirs += parts.joinToString("/") else files[parts.joinToString("/")] = e
    }
    val kids = mutableMapOf<String, MutableList<Row0>>()
    fun add(r: Row0) { kids.getOrPut(r.path.substringBeforeLast('/', "")) { mutableListOf() } += r }
    dirs.forEach { add(Row0(it, it.substringAfterLast('/'), it.count { c -> c == '/' }, true, null)) }
    files.forEach { (p, e) -> add(Row0(p, p.substringAfterLast('/'), p.count { c -> c == '/' }, false, e)) }
    val out = mutableListOf<Row0>()
    fun walk(p: String) { kids[p]?.sortedWith(compareBy<Row0> { !it.dir }.thenBy { it.name.lowercase() })?.forEach { out += it; if (it.dir) walk(it.path) } }
    walk("")
    return out
}

/** zip 成员的地址与 Info（键 = 来源 id + 路径，缓存目录按 mtime 分版本） */
private fun memberInfo(src: FileTransfer.Info, upload: Boolean, e: Entry): FileTransfer.Info {
    val q = Uri.encode(e.path)
    val url = (if (upload) "/v1/files/${src.artifactId}" else "/v1/artifacts/${src.artifactId}") + "/member?path=$q"
    val name = e.path.substringAfterLast('/')
    val key = "m" + Integer.toHexString((src.artifactId + "/" + e.path).hashCode()) + "-" + src.artifactId.takeLast(8)
    return FileTransfer.Info(key, name, name, e.ext, FileTransfer.mimeOf(e.ext), e.size, url, "", null, null, null, null, mtime = src.mtime)
}

/** 预览页 PMode.Archive：上方文件块，下面按目录平铺、目录可折叠（默认展开第一层），点能预览的成员进下一层预览页，其余交系统应用 */
@Composable
internal fun ArchiveView(src: FileTransfer.Info, upload: Boolean, onOpenMember: (FileTransfer.Info) -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    var entries by remember(src) { mutableStateOf<List<Entry>?>(null) }
    var truncated by remember(src) { mutableStateOf(false) }
    var total by remember(src) { mutableStateOf<Long?>(null) }
    var bad by remember(src) { mutableStateOf<String?>(null) }
    var n by remember { mutableIntStateOf(0) }
    LaunchedEffect(src, n) {
        bad = null
        runCatching { g.client.request("files.archive", if (upload) jsonOf("file_id" to src.artifactId) else jsonOf("artifact_id" to src.artifactId)) }
            .onSuccess { r ->
                entries = r.objs("entries").map { Entry(it.str("path") ?: "", it.long("size") ?: 0, it.long("csize") ?: 0, it.bool("dir") == true, it.bool("encrypted") == true, it.bool("unsafe") == true, it.str("ext") ?: "") }
                truncated = r.bool("truncated") == true
                total = r.long("total")
            }
            .onFailure { bad = if ((it as? RpcException)?.code == "bad_request") "bad" else "error" }
    }
    if (bad != null || entries != null) PreviewResult(bad == null)
    val rows = remember(entries) { entries?.let { rowsOf(it) } ?: emptyList() }
    var shut by remember(rows) { mutableStateOf(rows.filter { it.dir && it.depth >= 1 }.map { it.path }.toSet()) }
    val count = if (truncated) (src.files ?: total) else entries?.count { !it.dir }?.toLong() ?: src.files // 截断时只列了前 2000 项，个数用 Core 数的全部文件
    LazyColumn(Modifier.fillMaxSize().padding(horizontal = 20.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
        item {
            Row(Modifier.padding(vertical = 16.dp), verticalAlignment = Alignment.CenterVertically) {
                FileBadge("zip", "archive", 48)
                Column(Modifier.padding(start = 14.dp)) {
                    Text(src.name, style = MuseType.cardTitle, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Text(fileMeta(src.copy(files = count)), style = MuseType.caption, color = Muse.textSecondary)
                }
            }
        }
        when {
            bad == "bad" -> item { Text(tr(R.string.fp_bad_archive), style = MuseType.body, color = Muse.textSecondary) }
            bad != null -> item { Column(verticalArrangement = Arrangement.spacedBy(12.dp)) { Text(tr(R.string.ap_load_failed), style = MuseType.body, color = Muse.textSecondary); Pill(tr(R.string.ap_retry), { n++ }, compact = true) } }
            entries == null -> item { Column(verticalArrangement = Arrangement.spacedBy(12.dp)) { listOf(0.6f, 0.8f, 0.7f, 0.5f).forEach { SkeletonBar(it) } } }
            else -> {
                items(rows.filter { r -> shut.none { r.path.startsWith("$it/") } }, key = { (if (it.dir) "d:" else "f:") + it.path }) { r ->
                    if (r.dir) Row(Modifier.fillMaxWidth().heightIn(min = 44.dp).clip(RoundedCornerShape(12.dp)).clickable { shut = if (r.path in shut) shut - r.path else shut + r.path }
                        .padding(start = (8 + r.depth.coerceAtMost(4) * 20).dp, top = 10.dp, bottom = 10.dp, end = 8.dp), verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        Icon(if (r.path in shut) FamiliarIcons.chev else FamiliarIcons.expand, null, tint = Muse.textSecondary, modifier = Modifier.size(16.dp))
                        Icon(FamiliarIcons.folder, null, tint = Muse.textSecondary, modifier = Modifier.size(20.dp))
                        Text(r.name, style = MuseType.body, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    } else MemberRow(src, upload, r, snack, onOpenMember)
                }
                if (truncated) item { Text(tr(R.string.fp_truncated_fmt, entries!!.size), style = MuseType.caption, modifier = Modifier.padding(8.dp)) }
            }
        }
    }
}

@Composable
private fun MemberRow(src: FileTransfer.Info, upload: Boolean, r: Row0, snack: Snack, onOpenMember: (FileTransfer.Info) -> Unit) {
    val e = r.e!!
    val info = remember(src, e) { memberInfo(src, upload, e) }
    val acts = rememberFileActions(info)
    val why = when { e.encrypted -> tr(R.string.fp_encrypted); e.unsafe -> tr(R.string.fp_unsafe); tooBig(e) -> tr(R.string.fp_too_large); else -> null }
    val canPreview = e.ext !in ARCHIVE_EXT && opensInPreview(info.copy(previewUrl = null))
    Row(Modifier.fillMaxWidth().heightIn(min = 44.dp).clip(RoundedCornerShape(12.dp)).clickable {
        when { why != null -> snack.show(why); canPreview -> onOpenMember(info); else -> acts.fetch { acts.openExternal(it) } }
    }.padding(start = (8 + r.depth.coerceAtMost(4) * 20 + 26).dp, top = 8.dp, bottom = 8.dp, end = 8.dp), verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        FileBadge(e.ext, "", 20)
        Column(Modifier.weight(1f)) {
            Text(r.name, style = MuseType.body, color = if (why != null) Muse.textTertiary else Muse.text, maxLines = 1, overflow = TextOverflow.Ellipsis)
            if (FileTransfer.state.collectAsState().value[FileTransfer.keyOf(info)] != null) FileStatus(info.artifactId, "")
        }
        Text(fmtSize(e.size), style = MuseType.caption, color = Muse.textTertiary)
    }
}

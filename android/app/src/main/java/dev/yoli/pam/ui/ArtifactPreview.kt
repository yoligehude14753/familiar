// 产物预览页（规格 ~/Documents/pam-muse-ref/specs/artifacts-preview.md）：Overlay.Artifact(id) 全屏。聊天文件卡、简报卡、产物列表、搜索结果都进这里。
// 顶栏：圆形返回 + 居左单行标题 + 圆形 ⋯（分享 / 保存到“下载” / 用其他应用打开 / 复制全文 / 删除）。内容按类型：HTML（WebView 开 JS、不给文件访问、
// 演示翻页）、图片（缩放）、PDF（PdfRenderer）、代码 / JSON 高亮、markdown、文本、CSV 表格；office 有 preview_url 时 OfficeView 用 WebView（关 JS）看
// Core 转出的静态 HTML，没有或加载失败退回文件块；音视频 / 其他是文件块（打开 / 保存到“下载” / 分享）。
// 状态：骨架、没加载出来、已删除、连接断开、内容为空、只显示开头。下载走 net/FileTransfer（GET /v1/artifacts/{id}/file）。
// media-file-render（specs/media-file-render.md）：有 preview_url 的 office、音视频点卡也进这里（MFR-01/02）；音视频用系统 VideoView + MediaController 播缓存文件；
// 用户在聊天里发的文件（upload = true，id 是 file_id）也进这里，内容从 /v1/files/{id} 取，没有删除（MFR-03）；PDF 底部页码胶囊（MFR-05）；代码 / JSON / log 行号（MFR-06）。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import android.annotation.SuppressLint
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.pdf.PdfRenderer
import android.net.Uri
import android.os.ParcelFileDescriptor
import android.util.Base64
import android.view.ViewGroup
import android.webkit.ConsoleMessage
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceResponse
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.MediaController
import android.widget.VideoView
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.calculateCentroid
import androidx.compose.foundation.gestures.calculatePan
import androidx.compose.foundation.gestures.calculateZoom
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.draw.shadow
import androidx.compose.foundation.border
import androidx.compose.ui.input.pointer.positionChanged
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import dev.yoli.pam.Graph
import dev.yoli.pam.net.FileTransfer
import dev.yoli.pam.net.FileTransfer.Progress
import dev.yoli.pam.net.FileTransfer.Reason
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.str
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import java.io.File

/** 打开产物预览（聊天文件卡、简报卡等不在 MainScaffold 里的地方用）；MainScaffold 提供 → overlay = Overlay.Artifact(id) */
val LocalOpenArtifact = staticCompositionLocalOf<(String) -> Unit> { {} }
internal val LocalOpenFilePreview = staticCompositionLocalOf<(FileOpenReceipt) -> Unit> { {} }
internal val LocalFileOpenReceipt = staticCompositionLocalOf<FileOpenReceipt?> { null }

/** 只在该渲染分支已提交给 Compose 后通知。预取、加载中、退出时均没有结果。 */
@Composable
internal fun PreviewResult(ok: Boolean) {
    val receipt = LocalFileOpenReceipt.current ?: return
    LaunchedEffect(receipt, ok) { withFrameNanos { receipt.record(ok) } }
}

/** 主页面出错后 WebView 仍会触发完成回调。等画面可提交，忽略子资源的错误。 */
internal open class PreviewWebClient(private val receipt: FileOpenReceipt?) : WebViewClient() {
    private var failed = false
    override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
        if (request.isForMainFrame) { failed = true; receipt?.record(false) }
    }
    override fun onReceivedHttpError(view: WebView, request: WebResourceRequest, errorResponse: WebResourceResponse) {
        if (request.isForMainFrame) { failed = true; receipt?.record(false) }
    }
    override fun onPageFinished(view: WebView, url: String?) {
        if (failed || receipt == null) return
        view.postVisualStateCallback(0, object : WebView.VisualStateCallback() {
            override fun onComplete(requestId: Long) {
                if (!failed && view.isAttachedToWindow) receipt.record(true)
            }
        })
    }
}

/** 打开简报正文（聊天简报卡，cards-widgets §7.4）：同一个预览页，只是已删除时说“这封简报已经删除了” */
val LocalOpenLetter = staticCompositionLocalOf<(String) -> Unit> { {} }

/** 打开用户附件的预览（MFR-03）：ChatComposer UserFile 用；MainScaffold 提供 → Overlay.Artifact(fileId, upload = true) */
val LocalOpenUpload = staticCompositionLocalOf<(String) -> Unit> { {} }

/** 用户附件（MFR-03）：附件里的 name / size / mime 存着，预览页按它拼出 artifacts.get 的形状（上传文件没有 artifacts.get） */
object UploadSeed {
    private val m = java.util.concurrent.ConcurrentHashMap<String, FileTransfer.Info>()
    private val OFFICE_PREVIEW = setOf("docx", "pptx", "xlsx")
    fun info(fileId: String, name: String, mime: String, size: Long, url: String, preview: Boolean = true): FileTransfer.Info {
        val ext = name.substringAfterLast('.', "").lowercase()
        return FileTransfer.Info(fileId, name, name, ext, mime.ifBlank { FileTransfer.mimeOf(ext) }, size, url, "", null, null, null, null,
            mtime = 0, previewUrl = if (preview && ext in OFFICE_PREVIEW) "/v1/files/$fileId/preview" else null)
    }
    fun put(i: FileTransfer.Info) { m[i.artifactId] = i }
    fun get(id: String): FileTransfer.Info? = m[id]
}
/** 用户附件点了进不进预览页：同产物文件卡的规则（zip 等、转不了的 office 不进） */
fun uploadOpensInPreview(i: FileTransfer.Info): Boolean = opensInPreview(i)

/** 列表 / 卡片带过来的字段：标题立即显示，骨架按类型画（D1） */
object ArtifactSeed {
    data class Seed(val title: String, val ext: String, val viewer: String)
    private val m = java.util.concurrent.ConcurrentHashMap<String, Seed>()
    fun put(id: String, title: String?, ext: String?, viewer: String? = null) { m[id] = Seed(title ?: "", (ext ?: "").lowercase(), viewer ?: "") }
    fun get(id: String): Seed? = m[id]
}

internal enum class PMode { Site, Html, Image, Pdf, Media, Office, Archive, Other, Md, Csv, Json, Code, Text }
private val OFFICE = setOf("docx", "doc", "pptx", "ppt", "key", "xlsx", "xls", "odt", "odp", "ods", "pages", "numbers")
private val MEDIA = setOf("mp3", "m4a", "wav", "ogg", "aac", "flac", "opus", "mp4", "mov", "webm", "m4v", "3gp", "mkv")
private val AUDIO = setOf("mp3", "m4a", "wav", "ogg", "aac", "flac", "opus")
private val ARCHIVE_OTHER = setOf("rar", "7z", "tar", "gz", "tgz", "bz2", "xz")
private val IMAGE = setOf("png", "jpg", "jpeg", "gif", "webp", "svg", "bmp", "heic", "avif")
private val KIND_EXT = mapOf("markdown" to "md", "md" to "md", "letter" to "md", "text" to "txt", "code" to "txt", "csv" to "csv", "json" to "json", "html" to "html", "web" to "html")
private val TEXT_MODES = setOf(PMode.Md, PMode.Csv, PMode.Json, PMode.Code, PMode.Text)

internal fun previewMode(ext: String, viewer: String, binary: Boolean): PMode = when {
    viewer == "site" -> PMode.Site
    ext == "html" || ext == "htm" || viewer == "html" -> PMode.Html
    ext in IMAGE || viewer == "image" -> PMode.Image
    ext == "pdf" -> PMode.Pdf
    ext in MEDIA -> PMode.Media
    ext in OFFICE -> PMode.Office
    ext == "zip" -> PMode.Archive  // 压缩包内容列表（media-file-packages MF-04）；rar / 7z / tar 只有文件块
    ext == "md" || ext == "markdown" -> PMode.Md
    ext == "csv" -> PMode.Csv
    ext == "json" -> PMode.Json
    CodeHl.isCode(ext) -> PMode.Code
    binary -> PMode.Other
    else -> PMode.Text
}

/** 文件卡点开时是否进预览页：网页 / HTML / 图片 / PDF / 文本类 / 音视频（MFR-02）/ 有 preview_url 的 office（MFR-01，照 Muse Android 应用内看）；
 *  没有 preview_url 的 office、压缩包等下载后交系统应用 */
fun opensInPreview(info: FileTransfer.Info): Boolean {
    val m = previewMode(info.ext, info.viewer, true)
    return info.isSite || info.ext == "txt" || m in setOf(PMode.Html, PMode.Image, PMode.Pdf, PMode.Md, PMode.Csv, PMode.Json, PMode.Code, PMode.Media, PMode.Archive) ||
        (m == PMode.Office && info.previewUrl != null) || info.ext in ARCHIVE_OTHER  // rar / 7z 等进预览页给文件块与说明（MF-03）
}

private const val UPLOAD_TEXT_LIMIT = 1 shl 20
/** 用户附件拼成 artifacts.get 的形状（MFR-03）：文本取开头 1 MiB（Range），二进制只给文件信息，渲染组件按 url 自己取 */
private suspend fun loadUpload(g: Graph, id: String): PState {
    val i = UploadSeed.get(id) ?: return PState.Error
    val text = previewMode(i.ext, "", true) in TEXT_MODES || i.ext == "txt" || i.ext == "text" || i.mime.startsWith("text/")
    val file = buildJsonObject {
        put("artifact_id", i.artifactId); put("name", i.name); put("ext", i.ext); put("mime", i.mime); put("size", i.size); put("url", i.url)
        put("mtime", 1)  // 有文件（mtime 0 + size 0 会被当成“文件丢了”）
        i.previewUrl?.let { put("preview_url", it) }
    }
    if (!text) return PState.Ok(buildJsonObject { put("title", i.name); put("kind", "file"); put("binary", true); put("file", file) })
    return try {
        val (b, total) = FileTransfer.getHead(g, i.url, UPLOAD_TEXT_LIMIT)
        val content = if (b.size < total) String(b, Charsets.UTF_8).trimEnd('\uFFFD') else decodeText(b)
        PState.Ok(buildJsonObject { put("title", i.name); put("kind", "text"); put("binary", false); put("content", content); put("truncated", b.size < total); put("file", file) })
    } catch (e: CancellationException) { throw e } catch (e: FileTransfer.DownloadException) {
        when (e.reason) {
            Reason.Gone -> PState.Gone
            Reason.Auth, Reason.Network -> PState.Offline
            // 403（AuthZ）：不是「连不上」，是这件事不归你做 —— 不停在「恢复后自动加载」上空转
            Reason.Denied -> PState.Error
            else -> PState.Error
        }
    } catch (e: java.io.IOException) { PState.Offline }
}

private sealed interface PState {
    data object Loading : PState
    data object Error : PState
    data object Gone : PState
    data object Offline : PState
    data class Ok(val a: JsonObject) : PState
}

/** version > 0：看第 version 版（ArtifactVersions.kt），内容取 artifacts.version，菜单没有删除 / 历史版本，底部是「恢复为这一版」「下载这一版」 */
@Composable
fun ArtifactPreview(id: String, letter: Boolean = false, upload: Boolean = false, version: Int = 0, fileOpen: FileOpenReceipt? = null, onBack: () -> Unit) {
    val g = LocalGraph.current
    val ctx = LocalContext.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val trashState = LocalModules.current.state("trash")
    val openVersions = LocalOpenArtifactVersions.current
    val seed = remember(id) { if (upload) UploadSeed.get(id)?.let { ArtifactSeed.Seed(it.name, it.ext, "") } else ArtifactSeed.get(id) }
    var st by remember(id) { mutableStateOf<PState>(PState.Loading) }
    var tick by remember(id) { mutableIntStateOf(0) }
    var confirm by remember { mutableStateOf(false) }
    var renaming by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    var deleting by remember { mutableStateOf(false) }
    var member by remember(id) { mutableStateOf<FileTransfer.Info?>(null) }  // 压缩包里正在看的成员（MF-04）：同页再叠一层预览，返回回到列表

    LaunchedEffect(id, tick) {
        if (upload) { st = loadUpload(g, id).let { if (it is PState.Ok || st !is PState.Ok) it else st }; return@LaunchedEffect }
        suspend fun once(): PState = try {
            PState.Ok(if (version > 0) g.client.request("artifacts.version", jsonOf("artifact_id" to id, "version" to version))
                else g.client.request("artifacts.get", jsonOf("artifact_id" to id)))
        } catch (e: CancellationException) { throw e } catch (e: RpcException) {
            when (e.code) { "not_found" -> PState.Gone; "offline", "timeout" -> (st as? PState.Ok) ?: PState.Offline; else -> (st as? PState.Ok) ?: PState.Error }
        } catch (e: Exception) { (st as? PState.Ok) ?: PState.Error }
        // 「没加载出来」多半是请求恰好被一次重连掐断：自己再取几次（间隔递增），再不行才出「重试」按钮，不让用户去点（media-fetch.md §4）
        var r = once()
        var tries = 0
        while (r == PState.Error && tries < 3) { kotlinx.coroutines.delay(1500L * (tries + 1)); tries++; r = once() }
        st = r
    }
    // 断线时显示“连接断开”，恢复后自动重拉（D4）
    LaunchedEffect(id) { g.client.state.collect { if (it is ConnState.Connected && (st == PState.Offline || st == PState.Error)) tick++ } }
    // 本条被改写 → 重拉；被删 → 已删除（D10）
    LaunchedEffect(id) {
        g.client.events.collect { e ->
            if (upload || e.event != "artifacts.updated" || e.payload.str("artifact_id") != id || deleting) return@collect
            if (e.payload.str("change") == "removed") st = PState.Gone else if (version == 0) tick++  // 旧版内容不变（「当前」标记由列表页刷新）
        }
    }

    val a = (st as? PState.Ok)?.a
    val artifactSha = a?.str("sha256") ?: a?.str("artifact_sha256")
    // 旧版的文件另记一个键：下载进度、缓存目录和现在的版本分开；可见 SHA 同时绑定下载 URL、缓存与完成校验。
    val info = remember(a) { a?.obj("file")?.let { FileTransfer.Info.of(it) }?.let { base ->
        val versioned = if (version > 0) base.copy(artifactId = "$id@v$version") else base
        if (!artifactSha.isNullOrBlank() && versioned.sha256.isNullOrBlank()) versioned.copy(sha256 = artifactSha) else versioned
    } }
    val ext = info?.ext?.ifBlank { null } ?: seed?.ext?.ifBlank { null } ?: KIND_EXT[a?.str("kind") ?: ""] ?: ""
    val binary = a?.bool("binary") == true
    // 旧版的压缩包只给文件块：成员列表是现在那份
    val mode = previewMode(ext, info?.viewer ?: seed?.viewer ?: "", binary).let { if (version > 0 && it == PMode.Archive) PMode.Other else it }
    val title = a?.str("title") ?: seed?.title ?: ""
    val heading = if (version > 0) tr(R.string.av_version_fmt, version) + (if (title.isNotBlank()) " · $title" else "") else title
    val content = a?.str("content") ?: ""
    val isText = mode in TEXT_MODES && !binary

    fun failText(r: Reason, code: String? = null) = when (r) {
        Reason.Gone -> tr(if (upload) R.string.ap_upload_gone else if (letter) R.string.card_letter_deleted else R.string.ap_gone)
        Reason.Auth, Reason.Network -> tr(R.string.ap_offline)
        // 403（AuthZ）：一句「这件事不归你做」，不是「没加载出来」也不是「连接断开」
        Reason.Denied -> authzText(code)
        Reason.Size, Reason.Other -> tr(R.string.ap_load_failed)
    }
    var authRetried by remember { mutableStateOf(false) }
    /** quiet：页面本身在显示内容（HTML / 图片 / PDF）时失败由页面画“没加载出来 / 连接断开”，不再另弹 snackbar（两处说法不一） */
    fun withFile(quiet: Boolean = false, then: (File) -> Unit) {
        val i = info ?: return
        // quiet（页面自己画内容的 HTML / 图片 / PDF / 音视频）：页面会重建、预取可能正在下同一个文件，join 进去等同一次下载的结果
        FileTransfer.fetch(g, i, onError = { r ->
            when {
                r == Reason.Gone -> st = PState.Gone
                r == Reason.Auth && !authRetried -> { authRetried = true; withFile(quiet, then) }  // 免登录会自动换令牌，先静默重试一次（D9）
                quiet -> Unit
                else -> snack.show(failText(r), tr(R.string.ap_retry)) { withFile(quiet, then) }
            }
        }, join = quiet, onDone = then)
    }
    /** 复制全文：截断的文本（只拿到开头 1 MiB）先下载全文再复制；剪贴板放不下（Binder 上限）时提示没能复制 */
    fun copyAll() {
        fun put(s: String) = runCatching { copyText(ctx, s) }.onSuccess { snack.show(tr(R.string.copied_short)) }.onFailure { snack.show(tr(R.string.copy_failed)) }
        if (a?.bool("truncated") != true || info == null) { put(content); return }
        withFile { f -> g.scope.launch { val s = withContext(Dispatchers.IO) { runCatching { decodeText(f.readBytes()) }.getOrNull() }; withContext(Dispatchers.Main) { if (s != null) put(s) else snack.show(tr(R.string.copy_failed)) } } }
    }
    fun share(f: File) = runCatching { FileTransfer.share(ctx, f, info!!.mime, tr(R.string.fc_share_title)) }
    fun openExternal(f: File) {
        if (!FileTransfer.open(ctx, f, info!!.mime)) snack.show(tr(R.string.fc_no_app_fmt, info.ext.uppercase()), tr(R.string.fc_share)) { share(f) }
    }
    fun save(f: File) = g.scope.launch {
        val r = runCatching { FileTransfer.saveToDownloads(g.app, f, info!!.mime) }
        withContext(Dispatchers.Main) { r.onSuccess { snack.show(tr(R.string.fc_saved_fmt, it)) }.onFailure { snack.show(tr(R.string.fc_save_failed)) } }
    }
    // 「转发」给别人的是只读链接（T-144），系统「分享」发的是文件本身；先绑定当前可见版本的 SHA，旧预览不可转发新版。
    // expected_sha256 = 当前可见 a.sha256；旧预览未刷新而另一端重做时 Core 回 stale，禁止转发新版本。
    val visibleSha = artifactSha
    fun forward() = scope.launch {
        try {
            val (state, url) = ArtifactShare.checkLink(g, id, null, visibleSha)
            when (state) {
                AnnualReportShare.LinkState.READY -> url?.let { ArtifactShare.send(ctx, title, it) } ?: snack.show(tr(R.string.shl_forward_failed))
                AnnualReportShare.LinkState.STALE -> { snack.show(AnnualReportShare.staleTitle(tr(R.string.lang_code).startsWith("en"))); tick++ }
                else -> snack.show(tr(R.string.shl_forward_failed))
            }
        } catch (e: CancellationException) { throw e } catch (e: Exception) {
            if ((e as? RpcException)?.code == "not_found") st = PState.Gone else snack.show(tr(R.string.shl_forward_failed))
        }
    }
    fun unshare() = scope.launch { snack.show(tr(if (ArtifactShare.stop(g, id)) R.string.shl_stopped else R.string.shl_stop_failed)) }
    // 菜单里的「删除」：可恢复就直接放进回收站并给「撤销」，不先确认；回收站关着才弹确认框（永久删除）
    fun del() = scope.launch {
        if (deleting) return@launch
        busy = true; deleting = true
        val step = try { ArtifactDelete.trashOrConfirm(trashState) { g.client.request("artifacts.trash", jsonOf("artifact_id" to id)) } } finally { busy = false }
        if (step == ArtifactDelete.Step.Trashed) {
            // 这一页马上退出，「撤销」用全局 scope：页面没了也能恢复
            snack.show(tr(R.string.art_trashed), tr(R.string.undo)) {
                g.scope.launch {
                    val r = runCatching { g.client.request("trash.restore", jsonOf("artifact_id" to id)) }
                    withContext(Dispatchers.Main) { snack.show(tr(if (r.isSuccess) R.string.art_restored else R.string.art_restore_failed)) }
                }
            }
            onBack(); return@launch
        }
        deleting = false
        when (step) {
            ArtifactDelete.Step.Confirm -> confirm = true
            ArtifactDelete.Step.Gone -> st = PState.Gone
            else -> snack.show(tr(R.string.ap_delete_failed))
        }
    }
    fun remove() = scope.launch {
        if (deleting) return@launch
        busy = true; deleting = true
        try {
            g.client.request("artifacts.remove", jsonOf("artifact_id" to id))
            confirm = false; snack.show(tr(R.string.deleted))
            onBack()
        } catch (e: CancellationException) { throw e } catch (e: Exception) {
            deleting = false
            if ((e as? RpcException)?.code == "not_found") { confirm = false; st = PState.Gone } else snack.show(tr(R.string.ap_delete_failed))
        } finally { busy = false }
    }

    // 根容器自己吃掉点按：视频 / 音频页的 VideoView 不进 Compose 命中路径，空白处的点会落到下面的产物列表（MFR-02 qa）
    Column(Modifier.fillMaxSize().background(Muse.bg).pointerInput(Unit) { awaitPointerEventScope { while (true) awaitPointerEvent() } }) {
        // B4：纯文字菜单（和桌面一致）；分隔线只在上面有别的项时画。网页产物的“用其他应用打开”换成“在浏览器打开”（多文件网站下载是 zip，自定）
        PreviewTopBar(heading, onBack, menu = if (a == null) null else { close ->
            if (info != null) {
                MenuItem(tr(R.string.fc_share)) { close(); withFile { share(it) } }
                MenuItem(tr(R.string.fc_save_downloads)) { close(); withFile { save(it) } }
                if (info.isSite) MenuItem(tr(R.string.fc_open_browser)) {
                    close(); siteAbsUrl(g, info)?.let { u -> runCatching { ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(u))) } }
                } else MenuItem(tr(R.string.fc_open_with)) { close(); withFile { openExternal(it) } }
            }
            if (isText) MenuItem(tr(R.string.ap_copy_all)) { close(); copyAll() }
            if (!upload) {  // 上传文件不是产物，没有删除（MFR-03）
                if (version == 0) {
                    MenuItem(tr(R.string.rename)) { close(); renaming = true }
                    MenuItem(tr(R.string.shl_forward)) { close(); forward() }
                    if (a?.bool("shared") == true) MenuItem(tr(R.string.shl_shared_stop)) { close(); unshare() }
                    MenuItem(tr(R.string.av_history)) { close(); openVersions(id) }
                    HorizontalDivider(color = Muse.divider)
                    MenuItem(tr(R.string.delete), danger = true) { close(); del() }
                }
            }
        })
        if (!upload && version == 0) a?.obj("source")?.let { SourceLine(it) }
        val column = st !is PState.Ok || mode in TEXT_MODES || mode == PMode.Other || mode == PMode.Archive || (mode == PMode.Media && ext in AUDIO) || (mode == PMode.Office && info?.previewUrl == null)
        Box(Modifier.weight(1f).fillMaxWidth(), contentAlignment = Alignment.TopCenter) {
            val m = if (column) Modifier.widthIn(max = MuseType.CONTENT_MAX_DP.dp).fillMaxSize() else Modifier.fillMaxSize()
            CompositionLocalProvider(LocalFileOpenReceipt provides fileOpen) {
                Box(m) {
                    if (st == PState.Error || st == PState.Gone || st == PState.Offline) PreviewResult(false)
                    when (val s = st) {
                        PState.Gone -> PageState(PageKind.Info, tr(if (upload) R.string.ap_upload_gone else if (letter) R.string.card_letter_deleted else R.string.ap_gone), action = tr(R.string.back), onAction = onBack)
                        PState.Offline -> PageState(PageKind.Unreachable)
                        PState.Error -> PageState(PageKind.LoadFailed, onAction = { st = PState.Loading; tick++ })
                        PState.Loading -> Skeleton(mode)
                        is PState.Ok -> if (mode == PMode.Archive && info != null) ArchiveView(info, upload) { m -> UploadSeed.put(m); member = m }
                            else Body(s.a, mode, ext, info, content, { f -> withFile(then = f) }, { f -> withFile(quiet = true, then = f) },
                            { f -> openExternal(f) }, { f -> share(f) }, { st = PState.Gone }, { f -> save(f) })
                    }
                }
            }
        }
        if (version > 0 && a != null) HorizontalDivider(color = Muse.divider)
        if (version > 0 && a != null) VersionBar(id, a, onDownload = { withFile { save(it) } }, onRestored = onBack)
    }
    member?.let { m ->
        androidx.activity.compose.BackHandler { member = null }
        Box(Modifier.fillMaxSize().background(Muse.bg).pointerInput(Unit) { awaitPointerEventScope { while (true) awaitPointerEvent() } }) { ArtifactPreview(m.artifactId, upload = true) { member = null } }
    }
    if (renaming && a != null) ArtifactRenameDialog(id, a.str("title") ?: "", onDismiss = { renaming = false }, onGone = { st = PState.Gone })
    if (confirm) AlertDialog(
        onDismissRequest = { if (!busy) confirm = false },
        title = { Text(tr(R.string.ap_delete_title_fmt, title), style = MuseType.cardTitle) },
        text = { Text(tr(R.string.ap_delete_body), style = MuseType.body, color = Muse.textSecondary) },
        confirmButton = { TextButton({ remove() }, enabled = !busy) { Text(tr(R.string.delete), color = Muse.destructive) } },
        dismissButton = { TextButton({ confirm = false }, enabled = !busy) { Text(tr(R.string.cancel), color = Muse.text) } },
        containerColor = Muse.surface,
    )
}

/** 预览页「来自…」（T-146）：点了回到那个目标或那段对话；来源删了写明、不能点。点开由 MainScaffold 提供（kind = goal / session / main） */
val LocalOpenSource = androidx.compose.runtime.staticCompositionLocalOf<(String, String) -> Unit> { { _, _ -> } }

/** 文案同 Web lib/artifactSource.ts */
internal fun sourceLine(s: JsonObject): Pair<String, Pair<String, String>?> {
    val gone = s.bool("gone") == true
    val title = s.str("title")?.takeIf { it.isNotBlank() }
    return if (s.str("kind") == "goal") {
        val text = when { gone -> tr(R.string.src_goal_gone); title != null -> tr(R.string.src_goal_fmt, title); else -> tr(R.string.src_goal) }
        text to (if (gone) null else "goal" to (s.str("goal_id") ?: ""))
    } else {
        val main = s.str("session_kind") == "main"
        val text = when { gone -> tr(R.string.src_session_gone); main -> tr(R.string.src_main); title != null -> tr(R.string.src_session_fmt, title); else -> tr(R.string.src_session) }
        text to (if (gone) null else if (main) "main" to "" else "session" to (s.str("session_id") ?: ""))
    }
}

@Composable
private fun SourceLine(s: JsonObject) {
    val open = LocalOpenSource.current
    val (text, to) = sourceLine(s)
    val m = Modifier.fillMaxWidth().padding(start = 70.dp, end = 16.dp, bottom = 6.dp)
    if (to == null) Text(text, style = MuseType.caption, color = Muse.textSecondary, modifier = m)
    else Text(text, style = MuseType.caption, color = Muse.link, maxLines = 1, overflow = TextOverflow.Ellipsis,
        modifier = m.clickable(role = Role.Button, onClickLabel = text) { open(to.first, to.second) }.padding(vertical = 13.dp))
}

/** B2：左 44 圆形返回、标题居左单行省略（cardTitle）、右 44 圆形 ⋯ */
@Composable
private fun PreviewTopBar(title: String, onBack: () -> Unit, menu: (@Composable ColumnScope.(close: () -> Unit) -> Unit)?) {
    Row(Modifier.fillMaxWidth().background(Muse.bg).padding(horizontal = 14.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp)) {
        RoundIconButton(FamiliarIcons.back, tr(R.string.back), onClick = onBack)
        Text(title, style = MuseType.cardTitle, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f).semantics { heading() })
        if (menu != null) Box {
            var open by remember { mutableStateOf(false) }
            RoundIconButton(FamiliarIcons.more, tr(R.string.more), onClick = { open = true })
            DropdownMenu(open, { open = false }, containerColor = Muse.elevated, shape = RoundedCornerShape(16.dp)) { menu { open = false } }
        } else Spacer(Modifier.size(44.dp))
    }
}

@Composable
private fun RoundIconButton(icon: ImageVector, desc: String, flip: Boolean = false, enabled: Boolean = true, onClick: () -> Unit) {
    Box(
        Modifier.size(44.dp).alpha(if (enabled) 1f else 0.4f).clip(CircleShape).background(Muse.fill).clickable(enabled = enabled, onClickLabel = desc, onClick = onClick).semantics { role = Role.Button; contentDescription = desc },
        contentAlignment = Alignment.Center,
    ) { Icon(icon, null, tint = Muse.text, modifier = Modifier.size(20.dp).graphicsLayer { if (flip) scaleX = -1f }) }
}

@Composable
private fun MenuItem(text: String, danger: Boolean = false, onClick: () -> Unit) {
    DropdownMenuItem(text = { Text(text, style = MuseType.body, color = if (danger) Muse.destructive else Muse.text) }, onClick = onClick)
}

/** D2–D5、D8：整个预览区的一行说明 + 可选按钮（空文件、PDF 打不开等）：同整页状态居中骨架 */
@Composable
private fun Message(text: String, action: String? = null, onAction: () -> Unit = {}) {
    PreviewResult(false)
    PageState(PageKind.Info, text, action = action, onAction = if (action != null) onAction else null)
}

/** D1：文档类灰条，HTML / PDF / 图片灰块 */
@Composable
private fun Skeleton(mode: PMode) {
    if (mode in TEXT_MODES || mode in setOf(PMode.Office, PMode.Other, PMode.Media)) Column(Modifier.fillMaxWidth().padding(20.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        listOf(0.7f, 0.95f, 0.88f, 0.92f, 0.6f, 0.85f, 0.4f).forEach { SkeletonBar(it) }
    } else Box(Modifier.fillMaxSize().padding(16.dp)) { SkeletonBar(1f, 480.dp) }
}

@Composable
private fun TruncNote(on: Boolean) {
    if (on) Text(tr(R.string.ap_truncated), style = MuseType.caption, modifier = Modifier.padding(top = 16.dp))
}

@Composable
private fun Body(a: JsonObject, mode: PMode, ext: String, info: FileTransfer.Info?, content: String, withFile: ((File) -> Unit) -> Unit,
                 load: ((File) -> Unit) -> Unit, openExternal: (File) -> Unit, share: (File) -> Unit, onGone: () -> Unit, save: (File) -> Unit) {
    val binary = a.bool("binary") == true
    val truncated = a.bool("truncated") == true
    if (mode in TEXT_MODES && !binary && content.isBlank() && !truncated) return Message(tr(R.string.ap_empty))
    // 文件在磁盘上不见了（被外部删掉或移走）：Core stat 失败时 size 和 mtime 都是 0；真实的空文件 mtime 不为 0
    if (binary && info != null && info.size <= 0 && info.mtime <= 0 && mode != PMode.Site) return Message(tr(R.string.ap_file_missing))
    if (binary && info != null && info.size <= 0 && mode != PMode.Site) return Message(tr(R.string.ap_empty))
    if (mode in TEXT_MODES) PreviewResult(!binary && content.isNotBlank())
    val scroll = Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal = 20.dp, vertical = 12.dp)
    when (mode) {
        PMode.Site -> {  // 网页产物：开托管地址（多文件的 CSS/JS/图片按相对路径加载、脚本能跑），和桌面一样在应用内看；改写后按 mtime 重开
            val url = info?.let { siteAbsUrl(LocalGraph.current, it) }
            if (url != null) key(info.mtime) { SiteWebView(url, Modifier.fillMaxSize()) }
            else { PreviewResult(false); FileBlock(info, null, withFile, openExternal, share) }
        }
        PMode.Html -> if (info == null) Message(tr(R.string.ap_load_failed))
            else key(info.mtime) { HtmlView(info, load, if (truncated) "" else content, info.takeIf { it.pageUnit == "slides" }?.pages?.toInt() ?: 0) }
        PMode.Image -> if (info != null) key(info.mtime) { ImageView(info, load) } else Message(tr(R.string.ap_load_failed))
        PMode.Pdf -> if (info != null) key(info.mtime) { PdfView(info, load, openExternal, onGone) } else Message(tr(R.string.ap_load_failed))
        PMode.Office -> if (info?.previewUrl != null) key(info.mtime) { OfficeView(info, withFile, openExternal, share, save) } else FileBlock(info, null, withFile, openExternal, share, save)
        PMode.Media -> if (info != null) key(info.mtime) { MediaView(info, load, openExternal, audio = ext in AUDIO) } else Message(tr(R.string.ap_load_failed))
        PMode.Other -> FileBlock(info, tr(if (ext in ARCHIVE_OTHER) R.string.fp_archive_unsupported else R.string.ap_cant_preview), withFile, openExternal, share)
        PMode.Archive -> FileBlock(info, null, withFile, openExternal, share)  // 正常由外层 ArchiveView 画；没有文件信息时退回文件块
        PMode.Md -> SelectionContainer {
            Column(scroll) { MarkdownText(content, style = MuseType.body, doc = true, image = { DocImage(it) }); TruncNote(truncated) }
        }
        PMode.Csv -> CsvTable(content, truncated)
        PMode.Json -> CodeView(remember(content) { prettyJson(content) }, "json", truncated)
        PMode.Code -> CodeView(content, if (ext == "log") "" else CodeHl.langOf(ext), truncated)
        PMode.Text -> SelectionContainer { Column(scroll) { Text(content, style = MuseType.body); TruncNote(truncated) } }
    }
}

@OptIn(kotlinx.serialization.ExperimentalSerializationApi::class)
private val prettyFmt = Json { prettyPrint = true; prettyPrintIndent = "  " }
private fun prettyJson(s: String): String = runCatching { prettyFmt.encodeToString(JsonElement.serializer(), Json.parseToJsonElement(s)) }.getOrDefault(s)

/** C4 / C8：等宽、横向滚动不折行、可选中。MFR-06（自定）：左侧行号槽同字号、textTertiary、右对齐、不可选中、不随横向滚动；复制全文不带行号 */
@Composable
private fun CodeView(code: String, lang: String, truncated: Boolean) {
    val text = remember(code, lang) { CodeHl.annotate(code, lang) }
    val nums = remember(code) { val n = code.count { it == '\n' } + 1 - (if (code.endsWith('\n')) 1 else 0); (1..maxOf(n, 1)).joinToString("\n") }
    val mono = MuseType.body.copy(fontFamily = FontFamily.Monospace)
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal = 16.dp, vertical = 12.dp)) {
        Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(CodeHl.bg)) {
            Text(nums, color = Muse.textTertiary, softWrap = false, style = mono, textAlign = androidx.compose.ui.text.style.TextAlign.End,
                modifier = Modifier.padding(start = 12.dp, top = 16.dp, bottom = 16.dp, end = 10.dp).clearAndSetSemantics {})
            SelectionContainer(Modifier.weight(1f)) {
                Text(text, color = CodeHl.fg, softWrap = false, style = mono,
                    modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(top = 16.dp, bottom = 16.dp, end = 16.dp))
            }
        }
        TruncNote(truncated)
    }
}

/** 页内桥（所有 HTML 产物都带，和桌面 BRIDGE 同一套逻辑）：
 *  ① 存储：WebView 关了 DOM 存储，localStorage / sessionStorage 换成只在内存里的实现（关页即清，不存盘），读写它的演示不会因异常中断；
 *  ② 演示（N>1）：按钮经 evaluateJavascript 调 __pamStep(±1) 派发方向键；页码按页面实际显示的那一页报（带 active/current/present 类、或可见面积最大的 .slide），
 *  页内点击、页内按键、滚动翻页都跟；认不出当前页时才按派发次数计。页码用 console.log("__pam_page:n") 报给外面（WebChromeClient 截下，不注入 JS 接口，规格 §4）。
 *  外链由 shouldOverrideUrlLoading 交系统浏览器（E7）。 */
private const val SLIDE_BRIDGE = """<script>(function(){var N=__N__,syn=false,cur=1;
function ok(n){try{var s=window[n];s.setItem("__t","1");s.removeItem("__t");return true}catch(e){return false}}
function mk(){var m=Object.create(null),o={getItem:function(k){k=String(k);return k in m?m[k]:null},setItem:function(k,v){m[String(k)]=String(v)},removeItem:function(k){delete m[String(k)]},clear:function(){for(var k in m)delete m[k]},key:function(i){var ks=Object.keys(m);return i<ks.length?ks[i]:null}};Object.defineProperty(o,"length",{get:function(){return Object.keys(m).length}});return o}
["localStorage","sessionStorage"].forEach(function(n){if(!ok(n))try{Object.defineProperty(window,n,{value:mk(),configurable:true})}catch(e){}});
function clear(el){if(!el)return true;var c=getComputedStyle(el).backgroundColor;return c==="transparent"||/^rgba\(.*,\s*0\)/.test(c)}
addEventListener("DOMContentLoaded",function(){var d=document.documentElement;if(clear(d)&&clear(document.body))d.style.backgroundColor="Canvas"});
if(N<2)return;
function key(k){syn=true;try{var o={key:k,code:k,keyCode:k==="ArrowRight"?39:37,which:k==="ArrowRight"?39:37,bubbles:true,cancelable:true};
(document.activeElement||document.body||document).dispatchEvent(new KeyboardEvent("keydown",o));document.dispatchEvent(new KeyboardEvent("keyup",o))}finally{syn=false}}
function list(){var s=document.querySelectorAll(".slide");return s.length>1?s:document.querySelectorAll(".reveal .slides>section")}
function area(el){var r=el.getBoundingClientRect();if(!r.width||!r.height)return 0;var cs=getComputedStyle(el);if(cs.visibility==="hidden"||+cs.opacity<.05)return 0;return Math.max(0,Math.min(r.right,innerWidth)-Math.max(r.left,0))*Math.max(0,Math.min(r.bottom,innerHeight)-Math.max(r.top,0))}
function detect(){var s=list(),i,b=0,ba=0,sa=0;if(s.length<2)return 0;for(i=0;i<s.length;i++)if(/(^|\s)(active|current|present|is-active)(\s|$)/.test(s[i].className)||s[i].getAttribute("aria-current"))return i+1;
for(i=0;i<s.length;i++){var x=area(s[i]);if(x>ba){sa=ba;ba=x;b=i+1}else if(x>sa)sa=x}return ba>0&&ba>sa*1.2?b:0}
function rep(p){if(p&&p!==cur){cur=p;console.log("__pam_page:"+p)}}
var tm=0;function later(){clearTimeout(tm);tm=setTimeout(function(){rep(detect())},120)}
function moved(d){setTimeout(function(){rep(detect()||Math.min(N,Math.max(1,cur+d)));setTimeout(function(){rep(detect())},450)},60)}
window.__pamStep=function(d){key(d>0?"ArrowRight":"ArrowLeft");moved(d)};
addEventListener("keydown",function(e){if(syn)return;var d={ArrowRight:1,ArrowDown:1,PageDown:1," ":1,ArrowLeft:-1,ArrowUp:-1,PageUp:-1}[e.key];if(d)moved(d)},true);
var x0=null,y0=0;addEventListener("touchstart",function(e){x0=e.touches[0].clientX;y0=e.touches[0].clientY},{passive:true});
addEventListener("touchend",function(e){if(x0==null)return;var dx=e.changedTouches[0].clientX-x0,dy=e.changedTouches[0].clientY-y0;x0=null;
if(Math.abs(dx)>50&&Math.abs(dx)>Math.abs(dy)*1.5)window.__pamStep(dx<0?1:-1)},{passive:true});
addEventListener("click",later,true);addEventListener("scroll",later,true);addEventListener("hashchange",later);addEventListener("transitionend",later,true);
addEventListener("DOMContentLoaded",function(){rep(detect());try{new MutationObserver(later).observe(document.body,{subtree:true,attributes:true,attributeFilter:["class","style","hidden","aria-current"]})}catch(e){}});})();</script>"""
private const val PAGE_MSG = "__pam_page:"

private fun withSlideBridge(html: String, n: Int): String {
    val b = SLIDE_BRIDGE.replace("__N__", n.toString())
    val m = Regex("<head[^>]*>", RegexOption.IGNORE_CASE).find(html) ?: Regex("<html[^>]*>", RegexOption.IGNORE_CASE).find(html)
    return if (m != null) html.substring(0, m.range.last + 1) + b + html.substring(m.range.last + 1) else b + html
}

/** 和 Core 一样先按 UTF-8，不行再 GB18030 */
private fun decodeText(b: ByteArray): String = runCatching {
    Charsets.UTF_8.newDecoder().onMalformedInput(java.nio.charset.CodingErrorAction.REPORT).decode(java.nio.ByteBuffer.wrap(b)).toString()
}.getOrElse { String(b, charset("GB18030")) }

/** C1：内容从 /file 下载（FileTransfer 缓存，键带 mtime）后读成文本，不经 WS、不受 1 MiB 截断；下载失败时用 artifacts.get 的完整内容兜底 */
@Composable
private fun HtmlView(info: FileTransfer.Info, withFile: ((File) -> Unit) -> Unit, fallback: String, slides: Int) {
    val scope = rememberCoroutineScope()
    var html by remember { mutableStateOf<String?>(null) }
    var bad by remember { mutableStateOf(false) }
    var n by remember { mutableIntStateOf(0) }
    LaunchedEffect(n) {
        bad = false
        withFile { f -> scope.launch { withContext(Dispatchers.IO) { runCatching { decodeText(f.readBytes()) } }.onSuccess { html = it }.onFailure { bad = true } } }
    }
    val fail = FileTransfer.state.collectAsState().value[FileTransfer.keyOf(info)] as? Progress.Failed
    val failed = bad || fail != null
    val src = html ?: fallback.takeIf { failed && it.isNotBlank() }
    when {
        src != null && src.isBlank() -> Message(tr(R.string.ap_empty))
        src != null -> HtmlWeb(src, slides)
        failed -> LoadFailed(if (bad) null else fail?.reason) { n++ }
        else -> Downloading(info)
    }
}

/** 开 JS（演示翻页要跑），不给文件 / content 访问、不开 DOM 存储、不注入 JS 接口；http(s) 外链交系统浏览器（E7）。背景用页面自己的，没写时补 Canvas（AP-49） */
@SuppressLint("SetJavaScriptEnabled")
@Composable
private fun HtmlWeb(html: String, slides: Int) {
    val ctx = LocalContext.current
    val receipt = LocalFileOpenReceipt.current
    val doc = remember(html, slides) { withSlideBridge(html, slides) }
    var web by remember { mutableStateOf<WebView?>(null) }
    var ready by remember { mutableStateOf(false) }
    var page by remember { mutableIntStateOf(1) }
    Column(Modifier.fillMaxSize()) {
        Box(Modifier.weight(1f).fillMaxWidth()) {
            AndroidView({ c ->
                WebView(c).apply {
                    // Compose 已确定视口尺寸。WRAP_CONTENT 会让按视口高度布局的页面在 WebView 中量到 0。
                    layoutParams = ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)
                    settings.javaScriptEnabled = true
                    settings.allowFileAccess = false
                    settings.allowContentAccess = false
                    settings.domStorageEnabled = false
                    // AP-49：WebView 底色透明，用页面自己的背景；页面没写背景时桥里补 Canvas（按页面自己的配色方案），首帧前上面盖着骨架
                    setBackgroundColor(android.graphics.Color.TRANSPARENT)
                    webViewClient = object : PreviewWebClient(receipt) {
                        override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                            val u = request.url
                            if (u.scheme == "http" || u.scheme == "https") runCatching { ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(u.toString())).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
                            return true
                        }
                        override fun onPageFinished(view: WebView, url: String?) { super.onPageFinished(view, url); ready = true; view.requestFocus() }
                    }
                    webChromeClient = object : WebChromeClient() {
                        override fun onConsoleMessage(m: ConsoleMessage): Boolean {
                            val t = m.message() ?: return false
                            if (!t.startsWith(PAGE_MSG)) return false
                            t.removePrefix(PAGE_MSG).toIntOrNull()?.let { if (it in 1..slides) page = it }
                            return true
                        }
                    }
                    loadDataWithBaseURL(null, doc, "text/html", "utf-8", null)
                    web = this
                }
            }, Modifier.fillMaxSize(), onRelease = { it.destroy() })
            if (!ready) Box(Modifier.fillMaxSize().padding(16.dp)) { SkeletonBar(1f, 480.dp) }
        }
        if (slides > 1 && ready) Row(Modifier.fillMaxWidth().padding(vertical = 12.dp), horizontalArrangement = Arrangement.spacedBy(16.dp, Alignment.CenterHorizontally),
            verticalAlignment = Alignment.CenterVertically) {
            fun step(d: Int) = web?.evaluateJavascript("window.__pamStep&&window.__pamStep($d)", null)
            RoundIconButton(FamiliarIcons.back, tr(R.string.ap_prev_slide), enabled = page > 1) { step(-1) }
            Text(tr(R.string.ap_slide_pos_fmt, page, slides), style = MuseType.caption, modifier = Modifier.widthIn(min = 48.dp).semantics { liveRegion = LiveRegionMode.Polite })
            RoundIconButton(FamiliarIcons.back, tr(R.string.ap_next_slide), flip = true, enabled = page < slides) { step(1) }
        }
    }
}

/** docx / pptx / xlsx（artifact-builders）：Core 转成的静态 HTML，WebView 不开 JS、不给文件访问；外链交系统浏览器。转不出来退回文件块 */
@Composable
private fun OfficeView(info: FileTransfer.Info, withFile: ((File) -> Unit) -> Unit, openExternal: (File) -> Unit, share: (File) -> Unit, save: (File) -> Unit) {
    val g = LocalGraph.current
    val ctx = LocalContext.current
    var html by remember { mutableStateOf<String?>(null) }
    var bad by remember { mutableStateOf(false) }
    val receipt = LocalFileOpenReceipt.current
    LaunchedEffect(info.previewUrl) {
        runCatching { decodeText(FileTransfer.getBytes(g, info.previewUrl!!)) }.onSuccess { html = it }.onFailure { bad = true }
    }
    when {
        bad || html?.isBlank() == true -> { PreviewResult(false); FileBlock(info, tr(R.string.ap_office_no_preview), withFile, openExternal, share, save) }
        html == null -> Box(Modifier.fillMaxSize().padding(16.dp)) { SkeletonBar(1f, 480.dp) }
        else -> AndroidView({ c ->
            WebView(c).apply {
                settings.javaScriptEnabled = false
                settings.allowFileAccess = false
                settings.allowContentAccess = false
                settings.blockNetworkLoads = true
                settings.builtInZoomControls = true
                settings.displayZoomControls = false
                webViewClient = object : PreviewWebClient(receipt) {
                    override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                        val u = request.url
                        if (u.scheme == "http" || u.scheme == "https") runCatching { ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(u.toString())).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
                        return true
                    }
                }
                loadDataWithBaseURL(null, html!!, "text/html", "utf-8", null)
            }
        }, Modifier.fillMaxSize().clipToBounds(), onRelease = { it.destroy() }) // 不裁剪时白底画满整窗，盖住顶栏（返回 / ⋯ 看不见）
    }
}

/** 下载失败时页内只有一处说明（和桌面一致）：网络 / 令牌问题 → “连接断开，恢复后会自动加载”，连上后每 3 秒自动再取；其他 → “没加载出来”+ 重试 */
@Composable
private fun LoadFailed(reason: Reason?, retry: () -> Unit) {
    // 403（AuthZ）不是「连不上」：不挂「连接断开，恢复后会自动加载」，就地说一句「这件事不归你做」+ 重试按钮
    val offline = reason == Reason.Network || reason == Reason.Auth
    if (offline) {
        val conn by LocalGraph.current.client.state.collectAsState()
        LaunchedEffect(conn) { if (conn is ConnState.Connected) { kotlinx.coroutines.delay(3000); retry() } }
        PageState(PageKind.Unreachable) // 连上后自动再取，没有按钮
    } else { PreviewResult(false); PageState(PageKind.LoadFailed, onAction = retry) }
}

/** 下载进度（D1：二进制显示进度条与百分比）。retrying：上一段断了、正在接着下（断点续传，不是失败）；进度条从 .part 里已有的字节起画 */
@Composable
private fun Downloading(info: FileTransfer.Info, retrying: Boolean = false) {
    val ctx = LocalContext.current
    val p = FileTransfer.state.collectAsState().value[FileTransfer.keyOf(info)] as? Progress.Running
    val pct = when {
        p != null && p.percent > 0 -> p.percent
        info.size > 0 -> (FileTransfer.partialBytes(ctx, info) * 100 / info.size).toInt().coerceIn(0, 99)
        else -> 0
    }
    Column(Modifier.fillMaxWidth().padding(20.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        if (pct > 0) LinearProgressIndicator(progress = { pct / 100f }, modifier = Modifier.fillMaxWidth(), color = Muse.accent)
        else LinearProgressIndicator(Modifier.fillMaxWidth(), color = Muse.accent)
        Text(tr(if (retrying || p?.retrying == true) R.string.mf_retrying_fmt else R.string.fc_downloading_fmt, pct), style = MuseType.caption)
    }
}

private fun decodeSampled(f: File, maxPx: Int): Bitmap? {
    val o = BitmapFactory.Options().apply { inJustDecodeBounds = true }
    BitmapFactory.decodeFile(f.path, o)
    if (o.outWidth <= 0 || o.outHeight <= 0) return null
    var s = 1
    while (maxOf(o.outWidth, o.outHeight) / (s * 2) >= maxPx) s *= 2
    return BitmapFactory.decodeFile(f.path, BitmapFactory.Options().apply { inSampleSize = s })
}

/** 缩放（以画布中心为原点）后的平移：保持 point（画布坐标）在屏幕上不动；再限制在放大后的内容不露出画布边缘的范围里 */
private fun zoomPan(size: androidx.compose.ui.unit.IntSize, old: Float, new: Float, pan: Offset, point: Offset, drag: Offset = Offset.Zero): Offset {
    if (new <= 1f) return Offset.Zero
    val c = Offset(size.width / 2f, size.height / 2f)
    val p = (pan - (point - c)) * (new / old) + (point - c) + drag
    val mx = size.width * (new - 1f) / 2f
    val my = size.height * (new - 1f) / 2f
    return Offset(p.x.coerceIn(-mx, mx), p.y.coerceIn(-my, my))
}

/** 双指缩放（以双指中点为准）、拖动（不拖出画布）；双击在 适应 / 2× 间切换，放大以点击处为准（C3） */
private fun Modifier.zoomable(scale: MutableState<Float>, offset: MutableState<Offset>): Modifier = this
    .pointerInput(Unit) {
        detectTransformGestures { centroid, pan, zoom, _ ->
            val old = scale.value
            scale.value = (old * zoom).coerceIn(1f, 5f)
            offset.value = zoomPan(size, old, scale.value, offset.value, centroid, pan)
        }
    }
    .pointerInput(Unit) {
        detectTapGestures(onDoubleTap = { at ->
            if (scale.value > 1f) { scale.value = 1f; offset.value = Offset.Zero }
            else { offset.value = zoomPan(size, 1f, 2f, Offset.Zero, at); scale.value = 2f }
        })
    }
    .graphicsLayer { scaleX = scale.value; scaleY = scale.value; translationX = offset.value.x; translationY = offset.value.y }

/** C3：应用内显示，适应画布居中；SVG 用不开 JS 的 WebView */
@Composable
private fun ImageView(info: FileTransfer.Info, withFile: ((File) -> Unit) -> Unit) {
    var bmp by remember { mutableStateOf<ImageBitmap?>(null) }
    var svg by remember { mutableStateOf<String?>(null) }
    var err by remember { mutableStateOf(false) }
    var n by remember { mutableIntStateOf(0) }
    val scope = rememberCoroutineScope()
    LaunchedEffect(info.artifactId, n) {
        err = false
        withFile { f ->
            scope.launch {
                val r = withContext(Dispatchers.IO) {
                    runCatching {
                        if (info.ext == "svg") "svg" to Base64.encodeToString(f.readBytes(), Base64.NO_WRAP)
                        else "bmp" to (decodeSampled(f, 4096)?.asImageBitmap() ?: error("decode"))
                    }
                }
                r.onSuccess { (k, v) -> if (k == "svg") svg = v as String else bmp = v as ImageBitmap }.onFailure { err = true }
            }
        }
    }
    val scale = remember { mutableStateOf(1f) }
    val offset = remember { mutableStateOf(Offset.Zero) }
    val fail = FileTransfer.state.collectAsState().value[FileTransfer.keyOf(info)] as? Progress.Failed
    when {
        err -> { PreviewResult(false); PageState(PageKind.LoadFailed, onAction = { n++ }) }
        fail != null && bmp == null && svg == null -> LoadFailed(fail.reason) { n++ }
        // SVG 在禁用脚本的网页里作为图片显示。外层页面完成不代表图像解码成功。
        svg != null -> AndroidView({ c ->
            WebView(c).apply {
                settings.javaScriptEnabled = false; settings.allowFileAccess = false; settings.allowContentAccess = false
                settings.builtInZoomControls = true; settings.displayZoomControls = false
                loadDataWithBaseURL(null, "<html><body style=\"margin:0;display:grid;place-items:center;min-height:100vh\"><img style=\"max-width:100%;max-height:100vh\" src=\"data:image/svg+xml;base64,$svg\"></body></html>", "text/html", "utf-8", null)
            }
        }, Modifier.fillMaxSize().clipToBounds(), onRelease = { it.destroy() })
        bmp != null -> Box(Modifier.fillMaxSize().clip(RoundedCornerShape(0.dp)), contentAlignment = Alignment.Center) {
            PreviewResult(true)
            Image(bmp!!, info.title, Modifier.fillMaxSize().zoomable(scale, offset), contentScale = ContentScale.Fit)
        }
        else -> Downloading(info)
    }
}

/** C9：系统 PdfRenderer 逐页渲染进 LazyColumn；双指缩放、双击 适应 / 2×，平移不出画布（单指照常上下滚）；加密或损坏 → “这个 PDF 打不开” + 用其他应用打开 */
@Composable
private fun PdfView(info: FileTransfer.Info, withFile: ((File) -> Unit) -> Unit, openExternal: (File) -> Unit, onGone: () -> Unit) {
    var file by remember { mutableStateOf<File?>(null) }
    var renderer by remember { mutableStateOf<PdfRenderer?>(null) }
    var bad by remember { mutableStateOf(false) }
    val lock = remember { Mutex() }
    val scope = rememberCoroutineScope()
    var n by remember { mutableIntStateOf(0) }
    LaunchedEffect(info.artifactId, n) {
        withFile { f ->
            file = f
            scope.launch {
                val r = withContext(Dispatchers.IO) { runCatching { PdfRenderer(ParcelFileDescriptor.open(f, ParcelFileDescriptor.MODE_READ_ONLY)) } }
                r.onSuccess { renderer = it }.onFailure { bad = true }
            }
        }
    }
    // 离开页面 / 文件改写换新 renderer 时关旧的：放在应用级 scope 里关（组合内的 scope 离开时已取消，close 可能不执行）；等正在渲染的页画完再关
    val appScope = LocalGraph.current.scope
    DisposableEffect(renderer) { val r = renderer; onDispose { if (r != null) appScope.launch(Dispatchers.IO) { lock.withLock { runCatching { r.close() } } } } }
    val fail = FileTransfer.state.collectAsState().value[FileTransfer.keyOf(info)] as? Progress.Failed
    val r = renderer
    when {
        bad -> Message(tr(R.string.ap_pdf_bad), tr(R.string.fc_open_with)) { file?.let(openExternal) }
        fail != null && r == null -> LoadFailed(fail.reason) { n++ }
        r == null -> Downloading(info)
        else -> {
            var scale by remember { mutableStateOf(1f) }
            var pan by remember { mutableStateOf(Offset.Zero) }
            val list = rememberLazyListState()
            // MFR-05（自定）：底部居中页码胶囊，按第一个可见页算；滚动停下 1.5 秒后淡出（进页面先显示一下）
            var showPos by remember { mutableStateOf(true) }
            LaunchedEffect(list.isScrollInProgress) { if (list.isScrollInProgress) showPos = true else { kotlinx.coroutines.delay(1500); showPos = false } }
            BoxWithConstraints(Modifier.fillMaxSize().background(Muse.fill)) {
                val widthPx = with(LocalDensity.current) { maxWidth.toPx() }.toInt().coerceIn(320, 2048)
                LazyColumn(
                    state = list,
                    modifier = Modifier.fillMaxSize()
                        .pointerInput(Unit) {
                            awaitEachGesture {
                                awaitFirstDown(requireUnconsumed = false)
                                do {
                                    val ev = awaitPointerEvent()
                                    if (ev.changes.size >= 2) {
                                        val old = scale
                                        scale = (old * ev.calculateZoom()).coerceIn(1f, 4f)
                                        pan = zoomPan(size, old, scale, pan, ev.calculateCentroid(useCurrent = true), ev.calculatePan())
                                        ev.changes.forEach { if (it.positionChanged()) it.consume() }
                                    }
                                } while (ev.changes.any { it.pressed })
                            }
                        }
                        // 双击：放大时复位，否则以点击处放大到 2×（单指上下滚动仍归列表）
                        .pointerInput(Unit) {
                            detectTapGestures(onDoubleTap = { at ->
                                if (scale > 1f) { scale = 1f; pan = Offset.Zero } else { pan = zoomPan(size, 1f, 2f, Offset.Zero, at); scale = 2f }
                            })
                        }
                        .graphicsLayer { scaleX = scale; scaleY = scale; translationX = pan.x; translationY = pan.y },
                    contentPadding = PaddingValues(12.dp), verticalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    items(r.pageCount) { i -> PdfPage(r, lock, i, widthPx) }
                }
                if (r.pageCount > 1) AnimatedVisibility(showPos, Modifier.align(Alignment.BottomCenter).padding(bottom = 16.dp), enter = fadeIn(), exit = fadeOut()) {
                    Text(tr(R.string.ap_slide_pos_fmt, (list.firstVisibleItemIndex + 1).coerceAtMost(r.pageCount), r.pageCount), style = MuseType.caption, color = Muse.text,
                        modifier = Modifier.shadow(4.dp, CircleShape).clip(CircleShape).background(Muse.elevated)
                            .border(1.dp, Muse.divider, CircleShape).padding(horizontal = 12.dp, vertical = 6.dp))
                }
            }
        }
    }
}

@Composable
private fun PdfPage(r: PdfRenderer, lock: Mutex, index: Int, widthPx: Int) {
    var failed by remember(r, index, widthPx) { mutableStateOf(false) }
    val bmp by produceState<ImageBitmap?>(null, r, index, widthPx) {
        value = withContext(Dispatchers.IO) {
            runCatching {
                lock.withLock {
                    r.openPage(index).use { p ->
                        val h = (widthPx.toFloat() * p.height / p.width).toInt().coerceAtLeast(1)
                        val b = Bitmap.createBitmap(widthPx, h, Bitmap.Config.ARGB_8888)
                        b.eraseColor(android.graphics.Color.WHITE)
                        p.render(b, null, null, PdfRenderer.Page.RENDER_MODE_FOR_DISPLAY)
                        b.asImageBitmap()
                    }
                }
            }.getOrNull()
        }
        failed = value == null
    }
    val b = bmp
    if (index == 0 && (b != null || failed)) PreviewResult(b != null)
    if (b == null) Box(Modifier.fillMaxWidth().aspectRatio(0.707f).background(Muse.surface))
    else Image(b, null, Modifier.fillMaxWidth().aspectRatio(b.width.toFloat() / b.height), contentScale = ContentScale.FillWidth)
}

/** MFR-02：音视频应用内播放（系统 VideoView + MediaController，不加 ExoPlayer，自定）。先经 FileTransfer 下到缓存（进度条同 PDF / 图片），
 *  再播本地文件，令牌不进 URL。视频居中适应画布；音频上方文件信息、下方常驻控制条。播放失败 → 没加载出来 + 重试 + 用其他应用打开。离开页面 stopPlayback */
@Composable
private fun MediaView(info: FileTransfer.Info, withFile: ((File) -> Unit) -> Unit, openExternal: (File) -> Unit, audio: Boolean) {
    var file by remember { mutableStateOf<File?>(null) }
    var bad by remember { mutableStateOf(false) }
    var n by remember { mutableIntStateOf(0) }
    LaunchedEffect(info.artifactId, n) { if (file == null) withFile { file = it } }
    val fail = FileTransfer.state.collectAsState().value[FileTransfer.keyOf(info)] as? Progress.Failed
    val f = file
    // 失败自动接着下（断点续传，.part 里已有的字节不重下）：网络 / 令牌类连着时隔一会儿再来、不限次数；大小不对 / 其他最多自动 3 次，再不行才出「重试」按钮
    val conn by LocalGraph.current.client.state.collectAsState()
    var autoTries by remember(info.artifactId) { mutableIntStateOf(0) }
    // 403（AuthZ）一次就够：权限不是等一会儿就有的，别拿自动重试把同一句「不归你做」刷成一片
    val giveUp = fail != null && (fail.reason == Reason.Denied || (fail.reason != Reason.Network && fail.reason != Reason.Auth && autoTries >= 3))
    LaunchedEffect(fail, conn) {
        val r = fail?.reason ?: return@LaunchedEffect
        if (file != null || giveUp) return@LaunchedEffect
        if (r == Reason.Denied) return@LaunchedEffect
        if (r == Reason.Network || r == Reason.Auth) { if (conn !is ConnState.Connected) return@LaunchedEffect } else autoTries++
        kotlinx.coroutines.delay(2000)
        n++
    }
    when {
        bad -> PageState(PageKind.LoadFailed, onAction = { bad = false; n++ }) {
            // 播放失败另给「用其他应用打开」：放在说明下面、居中
            if (f != null) Pill(tr(R.string.fc_open_with), { openExternal(f) }, Modifier.padding(top = 16.dp), compact = true, kind = PillKind.Ghost)
        }
        f == null && fail != null && giveUp -> LoadFailed(fail.reason) { autoTries = 0; n++ }
        f == null -> Downloading(info, retrying = fail != null)
        audio -> Column(Modifier.fillMaxWidth().padding(horizontal = 20.dp, vertical = 16.dp), verticalArrangement = Arrangement.spacedBy(16.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                FileBadge(info.ext)
                Column(Modifier.padding(start = 14.dp).weight(1f)) {
                    Text(info.name, style = MuseType.cardTitle, maxLines = 2, overflow = TextOverflow.Ellipsis)
                    Text(fileMeta(info), style = MuseType.caption, maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
            }
            key(n) { Player(f, audio = true, Modifier.fillMaxWidth().height(72.dp)) { bad = true } }
        }
        else -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            key(n) { Player(f, audio = false, Modifier.fillMaxSize()) { bad = true } }
        }
    }
}

@Composable
private fun Player(f: File, audio: Boolean, modifier: Modifier, onError: () -> Unit) {
    val receipt = LocalFileOpenReceipt.current
    var mc by remember { mutableStateOf<MediaController?>(null) }
    var vv by remember { mutableStateOf<VideoView?>(null) }
    // VideoView 在 MATCH_PARENT 下按视频宽高比放大到适应画布（小视频不再按原始像素显示），FrameLayout 让它居中（MFR-02 qa）
    AndroidView({ c ->
        android.widget.FrameLayout(c).apply {
            val v = VideoView(c).also { vv = it }
            addView(v, android.widget.FrameLayout.LayoutParams(android.view.ViewGroup.LayoutParams.MATCH_PARENT, android.view.ViewGroup.LayoutParams.MATCH_PARENT, android.view.Gravity.CENTER))
            val ctl = MediaController(c).also { mc = it }
            ctl.setAnchorView(v)
            v.setMediaController(ctl)
            v.setOnErrorListener { _, _, _ -> receipt?.record(false); onError(); true }
            v.setOnInfoListener { _, what, _ ->
                if (what == android.media.MediaPlayer.MEDIA_INFO_VIDEO_RENDERING_START) receipt?.record(true)
                false
            }
            // 先停在第一帧（视频不自动播；音频控制条常驻）
            v.setOnPreparedListener { player ->
                if (audio && receipt != null) player.setOnMediaTimeDiscontinuityListener { _, timestamp ->
                    if (timestamp.mediaClockRate > 0f) receipt.record(true)
                }
                v.seekTo(1)
                if (audio) ctl.show(0) else ctl.show()
            }
            v.setVideoPath(f.path)
        }
    }, modifier, onRelease = { runCatching { mc?.hide() }; vv?.stopPlayback() })
}

/** C7：解析支持引号内逗号；首行表头吸顶、横向滚动，最多 1000 行并注明 */
internal fun parseCsv(s: String, limit: Int): Pair<List<List<String>>, Boolean> {
    val rows = mutableListOf<List<String>>()
    var row = mutableListOf<String>()
    val cell = StringBuilder()
    var q = false
    var i = 0
    val src = s.removePrefix("﻿")
    while (i < src.length) {
        val ch = src[i]
        if (q) {
            if (ch == '"') { if (i + 1 < src.length && src[i + 1] == '"') { cell.append('"'); i++ } else q = false } else cell.append(ch)
        } else when (ch) {
            '"' -> if (cell.isEmpty()) q = true else cell.append(ch)
            ',' -> { row.add(cell.toString()); cell.clear() }
            '\n', '\r' -> {
                if (ch == '\r' && i + 1 < src.length && src[i + 1] == '\n') i++
                row.add(cell.toString()); cell.clear(); rows.add(row); row = mutableListOf()
                if (rows.size > limit) return rows.take(limit + 1) to true
            }
            else -> cell.append(ch)
        }
        i++
    }
    if (cell.isNotEmpty() || row.isNotEmpty()) { row.add(cell.toString()); rows.add(row) }
    return rows to false
}

@OptIn(androidx.compose.foundation.ExperimentalFoundationApi::class)
@Composable
private fun CsvTable(text: String, truncated: Boolean) {
    val (rows, more) = remember(text) { parseCsv(text, 1000) }
    val head = rows.firstOrNull().orEmpty()
    val body = rows.drop(1).take(1000)
    val cols = rows.maxOfOrNull { it.size } ?: 0
    val widths = remember(rows) { (0 until cols).map { c -> (rows.take(200).maxOfOrNull { it.getOrNull(c)?.length ?: 0 } ?: 0).coerceIn(4, 28) * 9 + 24 } }
    val total = widths.sum().coerceAtLeast(1)
    @Composable fun Line(cells: List<String>, header: Boolean) = Row(Modifier.background(if (header) Muse.fill else Muse.bg)) {
        widths.forEachIndexed { c, w ->
            Text(cells.getOrNull(c) ?: "", style = MuseType.body, fontWeight = if (header) FontWeight.SemiBold else null, maxLines = 1, overflow = TextOverflow.Ellipsis,
                modifier = Modifier.width(w.dp).padding(horizontal = 10.dp, vertical = 6.dp))
        }
    }
    Column(Modifier.fillMaxSize().padding(top = 8.dp)) {
        Box(Modifier.weight(1f).fillMaxWidth().horizontalScroll(rememberScrollState())) {
            LazyColumn(Modifier.width(total.dp).fillMaxHeight()) {
                if (head.isNotEmpty()) stickyHeader { Line(head, true); HorizontalDivider(color = Muse.divider) }
                items(body) { r -> Line(r, false); HorizontalDivider(color = Muse.divider) }
            }
        }
        if (more) Text(tr(R.string.ap_csv_rows), style = MuseType.caption, modifier = Modifier.padding(horizontal = 20.dp, vertical = 8.dp))
        if (truncated) Text(tr(R.string.ap_truncated), style = MuseType.caption, modifier = Modifier.padding(horizontal = 20.dp, vertical = 8.dp))
    }
}

private val imgHttp by lazy { okhttp3.OkHttpClient.Builder().dns(dev.yoli.pam.net.SslipDns).callTimeout(20, java.util.concurrent.TimeUnit.SECONDS).build() }

/** C5：文档里单独一行的图片——绝对 http(s) 地址取回显示，相对路径（工作区资源）显示占位 */
@Composable
private fun DocImage(b: MdBlock.Image) {
    val abs = b.url.startsWith("http://") || b.url.startsWith("https://")
    val bmp by produceState<ImageBitmap?>(null, b.url) {
        if (!abs) return@produceState
        value = withContext(Dispatchers.IO) {
            runCatching {
                imgHttp.newCall(okhttp3.Request.Builder().url(b.url).build()).execute().use { r ->
                    val body = r.body?.takeIf { r.isSuccessful } ?: return@use null
                    val bytes = dev.yoli.pam.net.BodyCap.read(body.byteStream(), body.contentLength(), dev.yoli.pam.net.BodyCap.IMAGE_LIMIT) ?: return@use null
                    val o = BitmapFactory.Options().apply { inJustDecodeBounds = true }
                    BitmapFactory.decodeByteArray(bytes, 0, bytes.size, o)
                    var sm = 1; while (maxOf(o.outWidth, o.outHeight) / (sm * 2) >= 2048) sm *= 2
                    BitmapFactory.decodeByteArray(bytes, 0, bytes.size, BitmapFactory.Options().apply { inSampleSize = sm })?.asImageBitmap()
                }
            }.getOrNull()
        }
    }
    val v = bmp
    if (v != null) Image(v, b.alt, Modifier.fillMaxWidth().clip(RoundedCornerShape(8.dp)).aspectRatio(v.width.toFloat() / v.height), contentScale = ContentScale.FillWidth)
    else Text(b.alt.ifBlank { tr(R.string.ap_image_missing) }, style = MuseType.caption,
        modifier = Modifier.clip(RoundedCornerShape(8.dp)).background(Muse.fill).padding(16.dp))
}

/** C10–C12：文件块（类型色块 + 文件名 + 类型 · 大小 · 页数 + 简述）+ 主按钮“打开”：下载（进度）→ 交系统应用；没有能打开的应用提示并给“分享”。
 *  进页面不自动拉起外部应用。其他类型（zip、epub…）多一句“这种文件不能直接预览”和“分享” */
@OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)
@Composable
private fun FileBlock(info: FileTransfer.Info?, note: String?, withFile: ((File) -> Unit) -> Unit, openExternal: (File) -> Unit, share: (File) -> Unit, save: ((File) -> Unit)? = null) {
    if (info == null) return Message(tr(R.string.ap_load_failed))
    val running = FileTransfer.state.collectAsState().value[FileTransfer.keyOf(info)] as? Progress.Running
    Column(Modifier.fillMaxWidth().padding(horizontal = 20.dp, vertical = 16.dp), verticalArrangement = Arrangement.spacedBy(16.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            FileBadge(info.ext)
            Column(Modifier.padding(start = 14.dp).weight(1f)) {
                Text(info.name, style = MuseType.cardTitle, maxLines = 2, overflow = TextOverflow.Ellipsis)
                Text(fileMeta(info), style = MuseType.caption, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
        }
        info.summary?.takeIf { it.isNotBlank() && it != info.name && it != info.title }?.let { Text(it, style = MuseType.body, color = Muse.textSecondary) }
        if (note != null) Text(note, style = MuseType.body, color = Muse.textSecondary)
        if (running != null) Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
            if (running.percent > 0) LinearProgressIndicator(progress = { running.percent / 100f }, modifier = Modifier.fillMaxWidth(), color = Muse.accent)
            else LinearProgressIndicator(Modifier.fillMaxWidth(), color = Muse.accent)
            Text(tr(R.string.fc_downloading_fmt, running.percent), style = MuseType.caption)
        } else androidx.compose.foundation.layout.FlowRow(horizontalArrangement = Arrangement.spacedBy(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            // 窄屏 + 英文三个按钮一行放不下：换行，不裁掉「Share」
            Pill(tr(R.string.open), { withFile(openExternal) }, kind = PillKind.Primary)
            if (save != null) Pill(tr(R.string.fc_save_downloads), { withFile(save) })
            if (note != null) Pill(tr(R.string.fc_share), { withFile(share) })
        }
    }
}

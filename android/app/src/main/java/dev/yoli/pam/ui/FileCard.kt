// 文件卡（presentation kind=file，CONTRACT FileCard）：照 Muse——类型图标 + 文档标题 + 类型副标题（MF-01，大小 / 页数 / 简述在 ⋯ 顶部一行灰字）。
// media-file-packages：类型图标、状态行、文件动作、音频播放条、附件卡、压缩包列表在 FilePackages.kt；zip 点卡进预览页看内容（MF-04），音频卡内播放（MF-07），超过 12 个文件的清单卡（MF-05）。
// 点卡：网页、HTML / 图片 / PDF / 文本类、音视频、有 preview_url 的 office 进统一的产物预览页（ArtifactPreview.kt opensInPreview，media-file-render MFR-01/02）；
// 没有 preview_url 的 office、压缩包等下载到缓存、校验大小，FileProvider + ACTION_VIEW 交给 WPS / Office 等打开。
// 类型副标题：网页写“网页”，其余一律大写后缀（AP-51，与 web FileCard.tsx typeName 同一条规则）；徽标文字同后缀（最多 4 个字母）。
// ⋯ 菜单：预览（能进预览页的）、在浏览器打开（网页）、保存到“下载”、分享、用其他应用打开（HTML、office）。前三项与 web 同序；Muse ⋯ 里的具体项目未取证，自定。下载有进度条，失败在卡上说明原因并可重试。下载逻辑在 net/FileTransfer.kt。
// pptx / docx / pdf 卡上方显示首页缩略内容（Core /thumb；照 Muse ios-01 / ios-06，16:9，docx / pdf 从顶部裁）。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import android.annotation.SuppressLint
import android.content.Intent
import android.net.Uri
import android.webkit.WebResourceRequest
import android.webkit.WebView
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import dev.yoli.pam.net.FileTransfer
import dev.yoli.pam.net.FileTransfer.Progress
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonObject
import dev.yoli.pam.proto.arr
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.str
import dev.yoli.pam.net.AuthApi
import java.io.File
import java.util.Locale

@Composable
fun FileCard(d: JsonObject, presentationId: String, report: (String, String, Boolean) -> Unit) {
    if (d.str("viewer") == "bundle") return BundleCard(d)
    val info = remember(d) { FileTransfer.Info.of(d) } ?: return
    val g = LocalGraph.current
    val ctx = LocalContext.current
    val acts = rememberFileActions(info)
    val progress = FileTransfer.state.collectAsState().value[FileTransfer.keyOf(info)]
    val openPreview = LocalOpenFilePreview.current
    val onResult = { ok: Boolean -> report(presentationId, info.artifactId, ok) }
    val openVersions = LocalOpenArtifactVersions.current
    val inApp = remember(info) { opensInPreview(info) }
    fun openBrowser() {
        val url = siteAbsUrl(g, info) ?: return onResult(false)
        runCatching { ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url))) }.onFailure { onResult(false) }
    }
    fun preview() { ArtifactSeed.put(info.artifactId, info.title, info.ext, info.viewer); openPreview(FileOpenReceipt(presentationId, info.artifactId, report)) }
    var menu by remember { mutableStateOf(false) }
    val cardDelete = LocalCardDelete.current
    val title = remember(info) { fileTitle(info) }
    val group = fileGroup(info.ext, info.type)

    val running = progress as? Progress.Running
    Column(
        Modifier.fillMaxWidth().clip(Squircle16)
            .clickable(enabled = running == null, role = Role.Button, onClickLabel = if (inApp || info.isSite) tr(R.string.preview) else tr(R.string.open)) {
                if (inApp) preview() else acts.openFromCard { onResult(false) }
            }
            .padding(start = 10.dp, top = 10.dp, bottom = 10.dp, end = 2.dp),
    ) {
        if (info.ext in THUMB_EXT && info.thumbUrl != null) SlideThumb(info)
        if (group == "video") {
            // 能流式播的视频直接在卡里播（InlineVideo）；其余格式（avi / mkv 等系统播不了的）仍是占位 + 点开用其他应用
            if (InlineVideoLogic.isInline(d)) InlineVideo(info, title, onDownload = { acts.fetch { acts.save(it) } }, onOpenResult = onResult)
            else VideoPlaceholder(info)
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
            FileBadge(if (info.isSite) "site" else info.ext, info.type)
            Column(Modifier.padding(start = 12.dp).weight(1f)) {
                Text(title, style = MuseType.cardTitle, maxLines = 2, overflow = TextOverflow.Ellipsis)
                FileStatus(info.artifactId, cardType(info))  // 第二行只写类型（MF-01）；下载中 / 失败时换成进度、原因（MF-11）
            }
            Box {
                IconButton({ menu = true }, Modifier.semantics { contentDescription = tr(R.string.fc_more) }) {
                    Icon(FamiliarIcons.more, null, tint = Muse.textSecondary)
                }
                DropdownMenu(menu, { menu = false }, containerColor = Muse.elevated, shape = RoundedCornerShape(16.dp)) {
                    // 顶部一行灰字：类型 · 大小 · 页数 + 简述（MF-01）；Muse ⋯ 里的具体项目未取证，自定
                    FileMenuHeading(listOfNotNull(fileMeta(info), info.summary?.takeIf { it.isNotBlank() && it != info.name && it != info.title }).joinToString(" · "))
                    if (inApp) DropdownMenuItem({ Text(tr(R.string.preview), style = MuseType.body) }, { menu = false; preview() })
                    if (info.isSite) {
                        DropdownMenuItem({ Text(tr(R.string.fc_open_browser), style = MuseType.body) }, { menu = false; openBrowser() })
                        DropdownMenuItem({ Text(tr(R.string.fc_save_downloads), style = MuseType.body) }, { menu = false; acts.fetch { acts.save(it) } })
                        DropdownMenuItem({ Text(tr(R.string.fc_share), style = MuseType.body) }, { menu = false; acts.fetch { acts.share(it) } })
                    } else FileMenuItems(acts, { menu = false }, onOpenFailure = { onResult(false) })  // “用其他应用打开”对所有非网页类型都显示（MF-12）
                    if (d.str("file_id") == null) DropdownMenuItem({ Text(tr(R.string.av_history), style = MuseType.body) }, {
                        menu = false; ArtifactSeed.put(info.artifactId, info.title, info.ext, info.viewer); openVersions(info.artifactId)
                    })
                    cardDelete?.let { del -> DropdownMenuItem({ Text(tr(R.string.delete), style = MuseType.body.copy(color = Muse.destructive)) }, { menu = false; del() }) } // 只删聊天里这张卡，产物还在产物页
                }
            }
        }
        if (group == "audio") AudioBar(info, title, onOpenResult = onResult)
    }
}

/** 视频卡：缩略图位的灰块 + 类型图标 + 播放钮（Core 不截首帧，自定）；点了同卡片（进预览页播放） */
@Composable
private fun VideoPlaceholder(info: FileTransfer.Info) {
    Box(Modifier.padding(end = 8.dp, bottom = 8.dp).fillMaxWidth().aspectRatio(16f / 9f).clip(RoundedCornerShape(12.dp)).background(Muse.fill),
        contentAlignment = Alignment.Center) {
        FileBadge(info.ext, info.type)
        // 播放钮放右下角，不压住居中的类型图标（自定）
        Box(Modifier.align(Alignment.BottomEnd).padding(10.dp).size(44.dp).clip(androidx.compose.foundation.shape.CircleShape).background(Color(0x8C000000)), contentAlignment = Alignment.Center) {
            Icon(FamiliarIcons.playFilled, null, tint = Color.White, modifier = Modifier.size(20.dp))
        }
    }
}

/** 超过 12 个文件的清单卡（MF-05）：“另外 {n} 个文件”，点开进产物页（还没有按会话筛选） */
@Composable
private fun BundleCard(d: JsonObject) {
    val nav = LocalOpenNav.current
    val n = d.long("count") ?: 0
    val names = d.arr("names").mapNotNull { (it as? kotlinx.serialization.json.JsonPrimitive)?.content }.joinToString("、")
    Row(Modifier.fillMaxWidth().clip(Squircle16).clickable(role = Role.Button) { nav("artifacts", "", null) }.padding(12.dp),
        verticalAlignment = Alignment.CenterVertically) {
        FileBadge("", "file")
        Column(Modifier.padding(start = 12.dp).weight(1f)) {
            Text(tr(R.string.fc_more_files_fmt, n), style = MuseType.cardTitle, maxLines = 1)
            if (names.isNotBlank()) Text(names, style = MuseType.caption, color = Muse.textSecondary, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        Icon(FamiliarIcons.chev, null, tint = Muse.textSecondary, modifier = Modifier.size(16.dp))
    }
}

internal fun fileMeta(i: FileTransfer.Info): String {
    if (i.isSite) return listOfNotNull(tr(R.string.fc_type_site), i.files?.takeIf { it > 1 }?.let { tr(R.string.fc_files_fmt, it) },
        fmtSize(i.size).takeIf { i.size > 0 }).joinToString(" · ")
    val type = when (i.ext) {
        "html", "htm" -> tr(R.string.fc_type_site)
        "jpeg" -> "JPG"
        else -> i.ext.uppercase().ifBlank { tr(R.string.kind_file) }
    }
    val size = if (i.size > 0) fmtSize(i.size) else i.chars?.let { tr(R.string.fc_chars_fmt, it) }
    val files = i.files?.takeIf { it > 0 && i.ext == "zip" }?.let { tr(if (it == 1L) R.string.fc_files_one else R.string.fc_files_fmt, it) }  // 压缩包条目数（MF-04）
    val pages = i.pages?.takeIf { it > 0 }?.let {
        when (i.pageUnit) {
            // 英文单复数（1 page），中文同一句
            "sheets" -> tr(if (it == 1L) R.string.fc_sheets_one else R.string.fc_sheets_fmt, it)
            "rows" -> tr(if (it == 1L) R.string.fc_rows_one else R.string.fc_rows_fmt, it)
            "slides" -> tr(if (it == 1L) R.string.fc_slides_one else R.string.fc_slides_fmt, it)
            else -> tr(if (it == 1L) R.string.fc_pages_one else R.string.fc_pages_fmt, it)
        }
    }
    return listOfNotNull(type, files, size, pages).joinToString(" · ")
}

/** 有首页缩略内容的类型（Core 给 thumb_url） */
private val THUMB_EXT = setOf("pptx", "docx", "pdf")

/** 首页缩略图（16:9）：pptx 整页，docx / pdf 从顶部裁；带令牌取 PNG；取不到不占位 */
@Composable
private fun SlideThumb(info: FileTransfer.Info) {
    val g = LocalGraph.current
    var bmp by remember(info.thumbUrl, info.mtime) { mutableStateOf<androidx.compose.ui.graphics.ImageBitmap?>(null) }
    androidx.compose.runtime.LaunchedEffect(info.thumbUrl, info.mtime) {
        bmp = runCatching {
            val b = FileTransfer.getBytes(g, info.thumbUrl + if (info.mtime > 0) "?v=${info.mtime}" else "")
            withContext(Dispatchers.Default) { android.graphics.BitmapFactory.decodeByteArray(b, 0, b.size)?.asImageBitmap() }
        }.getOrNull()
    }
    bmp?.let {
        androidx.compose.foundation.Image(it, null, Modifier.padding(end = 8.dp, bottom = 8.dp).fillMaxWidth().aspectRatio(16f / 9f).clip(RoundedCornerShape(12.dp)),
            contentScale = androidx.compose.ui.layout.ContentScale.Crop, alignment = if (info.ext == "pptx") Alignment.Center else Alignment.TopCenter)
    }
}

fun fmtSize(n: Long): String = when {
    n < 1024 -> "$n B"
    n < 1024 * 1024 -> String.format(Locale.US, if (n < 10240) "%.1f KB" else "%.0f KB", n / 1024.0)
    n < 1024L * 1024 * 1024 -> String.format(Locale.US, "%.1f MB", n / 1048576.0)
    else -> String.format(Locale.US, "%.1f GB", n / 1073741824.0)  // MF-09
}

/** 网页产物的绝对地址（相对地址补上 Core 的 http 基址） */
internal fun siteAbsUrl(g: dev.yoli.pam.Graph, info: FileTransfer.Info): String? =
    g.store.session()?.let { s -> info.siteUrl?.let { if (it.startsWith("http")) it else AuthApi.httpBase(s.coreUrl) + it } }

/** 托管网页的 WebView（产物预览页用）。站内判断按站点根 /v1/sites/<token>/，入口在子目录时 ../ 链接也留在应用内 */
@SuppressLint("SetJavaScriptEnabled")
@Composable
internal fun SiteWebView(url: String, modifier: Modifier = Modifier) {
    val ctx = LocalContext.current
    val receipt = LocalFileOpenReceipt.current
    val base = remember(url) { Regex("^(.*?/v1/sites/[^/]+/)").find(url)?.groupValues?.get(1) ?: (url.substringBeforeLast('/') + "/") }
    AndroidView({ c ->
        WebView(c).apply {
            settings.javaScriptEnabled = true
            settings.allowFileAccess = false
            settings.allowContentAccess = false
            settings.domStorageEnabled = true
            webViewClient = object : PreviewWebClient(receipt) {
                override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                    val u = request.url.toString()
                    if (u.startsWith(base)) return false
                    if (request.url.scheme == "http" || request.url.scheme == "https") runCatching { ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(u))) }
                    return true
                }
            }
            // 网页里的“导出 / 下载”（artifact-builders）：http(s) 文件交系统下载器；data: 直接存进“下载”；blob: 由页内脚本读成 data: 交回来再存。
            // 接口只认 onDownloadStart 之后的那一次调用，页面不能自己随便往“下载”里写
            val pending = java.util.concurrent.atomic.AtomicReference<Pair<String, String>?>(null)
            addJavascriptInterface(object {
                @android.webkit.JavascriptInterface
                fun save(dataUrl: String) {
                    val (name, mime) = pending.getAndSet(null) ?: return
                    // 只收 data: 且不超过 50 MB；带了类型时要和下载开始时的类型一致（页面不能在这个窗口里换成别的内容）
                    if (!dataUrl.startsWith("data:") || dataUrl.length > SITE_DL_MAX) return
                    val type = dataUrl.substring(5, dataUrl.indexOf(',').coerceAtLeast(5)).substringBefore(';')
                    if (type.isNotBlank() && mime != "application/octet-stream" && !type.equals(mime, ignoreCase = true)) return
                    saveDataUrl(c, dataUrl, name, mime)
                }
            }, "FamiliarDownload")
            setDownloadListener { u, _, disposition, mimetype, _ ->
                val name = android.webkit.URLUtil.guessFileName(u, disposition, mimetype)
                val mime = mimetype?.takeIf { it.isNotBlank() } ?: "application/octet-stream"
                when {
                    u.startsWith("data:") -> saveDataUrl(c, u, name, mime)
                    u.startsWith("blob:") -> {
                        pending.set(name to mime)
                        evaluateJavascript("fetch(${org.json.JSONObject.quote(u)}).then(r=>r.blob()).then(b=>{const f=new FileReader();" +
                            "f.onload=()=>FamiliarDownload.save(f.result);f.readAsDataURL(b)})", null)
                    }
                    u.startsWith("http") -> runCatching { ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(u))) }
                }
            }
            loadUrl(url)
        }
    }, modifier, onRelease = { it.destroy() })
}

/** 页内导出（data: 编码后）的长度上限，约 50 MB 原文件 */
private const val SITE_DL_MAX = 70 * 1024 * 1024

/** data:…;base64,… 存进系统“下载”，存好弹提示 */
private fun saveDataUrl(c: android.content.Context, dataUrl: String, name: String, mime: String) {
    val comma = dataUrl.indexOf(',')
    if (comma < 0) return
    val head = dataUrl.substring(5, comma)
    val bytes = runCatching {
        if (head.endsWith(";base64")) android.util.Base64.decode(dataUrl.substring(comma + 1), android.util.Base64.DEFAULT)
        else Uri.decode(dataUrl.substring(comma + 1)).toByteArray()
    }.getOrNull() ?: return
    val type = head.substringBefore(';').ifBlank { mime }
    kotlinx.coroutines.CoroutineScope(Dispatchers.IO).launch {
        val r = runCatching {
            val f = File(c.cacheDir, "site-dl/$name").apply { parentFile?.mkdirs(); writeBytes(bytes) }
            FileTransfer.saveToDownloads(c, f, type).also { f.delete() }
        }
        withContext(Dispatchers.Main) {
            android.widget.Toast.makeText(c, r.map { tr(R.string.fc_saved_fmt, it) }.getOrElse { tr(R.string.fc_save_failed) }, android.widget.Toast.LENGTH_SHORT).show()
        }
    }
}

// 文件卡的下载链路：GET /v1/artifacts/{id}/file（Bearer）→ cacheDir/files/<artifact_id>/<文件名>（先写 .part，校验大小后改名）→
// FileProvider + ACTION_VIEW 交给系统里的应用打开（pptx 走 WPS / Office），或 ACTION_SEND 分享，或经 MediaStore 存进“下载”。
// 下载在进程级 scope 里跑（离开聊天页不打断），进度与失败按 artifact_id 放在 state 里，卡片重组时接着显示。
// 用法：FileTransfer.fetch(graph, info) { file -> FileTransfer.open(ctx, file, info.mime) }；FileTransfer.state 观察进度
// 断点续传由 ResumableDownload 做（Range + If-Range，连接每分钟断一次也一段一段下完，docs/design/media-fetch.md）；
// 后台预取（MediaPrefetch，Wi-Fi 下收到带视频的卡就先下）走同一条路，失败静默不挂红字，用户点开时并进这次下载。
package dev.yoli.pam.net

import android.content.ActivityNotFoundException
import android.content.ClipData
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.provider.MediaStore
import android.webkit.MimeTypeMap
import androidx.core.content.FileProvider
import dev.yoli.pam.Graph
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.str
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonObject
import okhttp3.Request
import okhttp3.Response
import java.io.File
import java.io.IOException
import java.security.MessageDigest
import java.util.concurrent.TimeUnit

object FileTransfer {
    /** 文件卡数据（CONTRACT FileCard）里端上要用的部分 */
    data class Info(val artifactId: String, val name: String, val title: String, val ext: String, val mime: String, val size: Long,
                    val url: String, val viewer: String, val pages: Long?, val pageUnit: String?, val summary: String?, val chars: Long?,
                    val siteUrl: String? = null, val files: Long? = null, val downloadName: String = name,
                    /** 文件修改时间 ms（CONTRACT FileCard.mtime）：缓存键带它，产物改写后不复用旧文件 */
                    val mtime: Long = 0,
                    /** docx / pptx / xlsx：Core 转成的静态 HTML 预览页、首页缩略图（artifact-builders） */
                    val previewUrl: String? = null, val thumbUrl: String? = null,
                    /** 类型分组（CONTRACT FileCard.type：doc|slides|sheet|web|code|image|pdf|audio|video|archive|file，media-file-packages MF-02）；清单卡 viewer=bundle */
                    val type: String = "",
                    /** 可见内容版本（年报分享/预览绑定）；非空时下载 URL、缓存路径及下完校验都使用同一 SHA-256 */
                    val sha256: String? = null) {
        /** 网页产物（artifact.create_web_static）：点开走 Core 托管地址 siteUrl，下载 / 分享是整站 zip（downloadName） */
        val isSite get() = viewer == "site" && !siteUrl.isNullOrBlank()
        val isHtml get() = !isSite && (viewer == "html" || ext == "html" || ext == "htm")

        companion object {
            fun of(d: JsonObject): Info? {
                val id = d.str("artifact_id") ?: return null
                val path = d.str("path") ?: ""
                val name = d.str("name") ?: path.substringAfterLast('/').replace(Regex("^art_[0-9a-f]{12}-"), "").ifBlank { d.str("title") ?: id }
                val ext = (d.str("ext") ?: name.substringAfterLast('.', "")).lowercase()
                val site = d.str("viewer") == "site" && d.str("site_url") != null
                return Info(id, if (site) d.str("title") ?: name else name, d.str("title") ?: name, ext,
                    d.str("download_mime") ?: d.str("mime") ?: mimeOf(ext), d.long("size") ?: 0, d.str("url") ?: "/v1/artifacts/$id/file",
                    d.str("viewer") ?: "", d.long("pages"), d.str("page_unit"), d.str("summary"), d.long("chars"),
                    d.str("site_url"), d.long("files"), d.str("download_name") ?: name, d.long("mtime") ?: 0,
                    d.str("preview_url"), d.str("thumb_url"), d.str("type") ?: "", d.str("sha256"))
            }
        }
    }

    sealed interface Progress {
        /** done / total：已下字节与总字节（总数未知为 0）；retrying：上一段断了、正在接着下（卡上写「重新连接，接着下载」，不是失败） */
        data class Running(val percent: Int, val done: Long = 0, val total: Long = 0, val retrying: Boolean = false) : Progress
        /** code：403（[Reason.Denied]）时 Core 给的那个码，界面按它取那一句话；其余为 null */
        data class Failed(val reason: Reason, val code: String? = null) : Progress
    }

    /**
     * 取文件失败的四种处置（判据只来自 [ApiError]，不在这里写 `== 401`）：
     *   Auth    = 401（AuthN）：令牌不认 → 免登录会换令牌，静默重试一次；
     *   Denied  = 403（AuthZ）：认得出你是谁，只是这个文件 / 这件事不归你做 → 只提示一句，不重试、不清登录态；
     *   Gone    = 404：文件没了；
     *   Size / Network / Other：大小对不上 / 网络 / 其它业务错。
     */
    enum class Reason { Auth, Denied, Gone, Size, Network, Other }
    class DownloadException(val reason: Reason, msg: String, val code: String? = null) : IOException(msg)

    private val _state = MutableStateFlow<Map<String, Progress>>(emptyMap())
    val state: StateFlow<Map<String, Progress>> = _state

    fun mimeOf(ext: String): String = when (ext) {
        "pptx" -> "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        "docx" -> "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        "xlsx" -> "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        "md" -> "text/markdown"
        else -> MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext) ?: "application/octet-stream"
    }

    /** 路径里的一段：去掉分隔符和保留字符；`.` / `..`（只剩点）会让路径回到上一层，一律换成 `_`——
     *  否则 artifact_id 是 `..` 时缓存目录 = cacheDir 本身，evict 一删就是整个 cacheDir（含正在装的安装包） */
    internal fun safeName(n: String): String =
        n.replace(Regex("[/\\\\\u0000:*?\"<>|]"), "_").trim().ifBlank { "file" }.let { if (it.all { c -> c == '.' }) it.replace('.', '_') else it }.take(120)

    internal fun cachePath(cacheDir: File, info: Info): File =
        File(File(cacheDir, "files/${safeName(info.artifactId)}" + (if (info.mtime > 0) "/v${info.mtime}" else "") +
            (if (!info.sha256.isNullOrBlank()) "/s${safeName(info.sha256.lowercase())}" else "")), safeName(info.downloadName))

    private fun sha256Of(file: File): String? = runCatching {
        val md = MessageDigest.getInstance("SHA-256")
        file.inputStream().use { input -> val buf = ByteArray(64 * 1024); while (true) { val n = input.read(buf); if (n <= 0) break; md.update(buf, 0, n) } }
        md.digest().joinToString("") { "%02x".format(it) }
    }.getOrNull()

    fun cacheFile(ctx: Context, info: Info): File = cachePath(ctx.cacheDir, info)

    internal fun evictPath(cacheDir: File, id: String): File = File(cacheDir, "files/${safeName(id)}")

    /** Core 删了这些附件（files.deleted）：本地下载缓存一起删 */
    fun evict(ctx: Context, ids: List<String>) {
        for (id in ids) runCatching { evictPath(ctx.cacheDir, id).deleteRecursively() }
    }

    /** 已下载且大小对得上的缓存（没有 size 的旧卡只要非空就算）。网页产物不用缓存：artifact.edit 后 id 和下载名都不变，每次重新打包下载 */
    fun cached(ctx: Context, info: Info): File? {
        if (info.isSite) return null
        val f = cacheFile(ctx, info)
        if (!f.isFile || f.length() <= 0 || (info.size > 0 && f.length() != info.size)) return null
        val want = info.sha256?.trim()?.lowercase()
        if (!want.isNullOrEmpty()) {
            if (sha256Of(f) != want) { runCatching { f.delete() }; return null }
        }
        return f
    }

    private val flights = SingleFlight<String, File>()
    /** 正在后台预取的文件（还没有用户在等）：失败不显示、用户点开时并进这次下载 */
    private val prefetching: MutableSet<String> = java.util.concurrent.ConcurrentHashMap.newKeySet()

    /** .part 里已经有多少字节（续传的起点）；没有为 0。预览页重新进入时据此先画出进度 */
    fun partialBytes(ctx: Context, info: Info): Long = cacheFile(ctx, info).let { File(it.parentFile, it.name + ".part") }.takeIf { it.isFile }?.length() ?: 0L

    /** 下载（已缓存直接回调）；同一个文件同时只下一次。onDone / onError 在主线程回调。
     *  已在下载时：join = true 等这次下完一起回调（聊天图片格重建后接着等，A7）；默认忽略（连点不重复打开 / 分享）。
     *  正在后台预取（[prefetch]）时来的用户请求一律并进去：预取没有人在等，用户点开就是要它，不能被当成连点忽略。
     *  silent = true 是预取：不持唤醒锁、失败不进 state（卡上不出红字），只在下完时回调 */
    fun fetch(g: Graph, info: Info, onError: (Reason) -> Unit = {}, join: Boolean = false, silent: Boolean = false, onDone: (File) -> Unit) {
        cached(g.app, info)?.let { onDone(it); return }
        val id = keyOf(info)
        val waiter = SingleFlight.Waiter<File>(onDone) { e -> onError((e as? DownloadException)?.reason ?: if (e is IOException) Reason.Network else Reason.Other) }
        val promote = !silent && prefetching.remove(id)
        if (!flights.begin(id, waiter, join || promote)) return
        if (silent) prefetching.add(id)
        _state.update { it + (id to Progress.Running(0, partialBytes(g.app, info), info.size)) }
        g.scope.launch {
            val r = runCatching { if (silent) download(g, info) else dev.yoli.pam.service.WakeHold.hold(g.app) { download(g, info) } } // 下载期间息屏不打盹（预取不持锁）
            withContext(Dispatchers.Main) {
                val ws = flights.finish(id)
                val quiet = prefetching.remove(id) // 到结束时还是预取、没人并进来：失败不挂红字
                r.onSuccess { f -> _state.update { it - id }; ws.forEach { it.onDone(f) } }
                    .onFailure { e ->
                        val de = e as? DownloadException
                        val reason = de?.reason ?: if (e is IOException) Reason.Network else Reason.Other
                        // 403（AuthZ）：就地在主框架弹一句「这件事不归你做」，别的什么都不做——不清登录态、不重试、不跳配对页
                        if (reason == Reason.Denied) g.notice(dev.yoli.pam.ui.authzText(de?.code))
                        _state.update { if (quiet) it - id else it + (id to Progress.Failed(reason, de?.code)) }
                        ws.forEach { it.onError(e) }
                    }
            }
        }
    }

    /** 下载单飞/进度键：同一 artifact_id 的 A 旧内容和 B 新内容（mtime/size 变）绝不能并进同一次在途下载。 */
    fun keyOf(info: Info): String {
        val base = if (info.mtime > 0) "${info.artifactId}@${info.mtime}:${info.size}" else info.artifactId
        return if (!info.sha256.isNullOrBlank()) "$base:${info.sha256.lowercase()}" else base
    }

    fun isRunning(artifactId: String): Boolean = flights.isRunning(artifactId)

    /** 后台预取：[fetch] 的 silent 版。已缓存 / 已在下就什么都不做 */
    fun prefetch(g: Graph, info: Info) {
        if (cached(g.app, info) != null || flights.isRunning(keyOf(info))) return
        fetch(g, info, silent = true) {}
    }

    /** 节点命令用（photos.save）：同 fetch 的下载与续传，挂起直到下完，不走主线程回调；已缓存直接返回 */
    suspend fun fetchNow(g: Graph, info: Info): File = withContext(Dispatchers.IO) {
        cached(g.app, info) ?: flights.runOrJoin(keyOf(info), deliver = { withContext(Dispatchers.Main) { it() } }) {
            // 和 [fetch] 共用同一个单飞表：用户点开 / 后台预取正在下同一个产物时并进去，不再并发写同一份 .part
            try {
                dev.yoli.pam.service.WakeHold.hold(g.app) { download(g, info) }
            } finally {
                _state.update { it - keyOf(info) }
            }
        }
    }

    /** 存进 MediaStore 的 relativePath（Movies/Familiar/、Pictures/Familiar/、Download/Familiar/，见 MediaRows.saveDir）；返回 (保存的文件名, uri) */
    suspend fun saveToMedia(ctx: Context, f: File, name: String, mime: String, relativePath: String): Pair<String, Uri> = withContext(Dispatchers.IO) {
        val cr = ctx.contentResolver
        val coll = when {
            mime.startsWith("video/") -> MediaStore.Video.Media.EXTERNAL_CONTENT_URI
            mime.startsWith("image/") -> MediaStore.Images.Media.EXTERNAL_CONTENT_URI
            else -> MediaStore.Downloads.EXTERNAL_CONTENT_URI
        }
        val values = ContentValues().apply {
            put(MediaStore.MediaColumns.DISPLAY_NAME, safeName(name))
            put(MediaStore.MediaColumns.MIME_TYPE, mime)
            put(MediaStore.MediaColumns.RELATIVE_PATH, relativePath)
            put(MediaStore.MediaColumns.IS_PENDING, 1)
        }
        val item = cr.insert(coll, values) ?: throw IOException("MediaStore insert failed")
        try {
            cr.openOutputStream(item)?.use { o -> f.inputStream().use { it.copyTo(o) } } ?: throw IOException("no output stream")
            cr.update(item, ContentValues().apply { put(MediaStore.MediaColumns.IS_PENDING, 0) }, null, null)
        } catch (e: Exception) {
            cr.delete(item, null, null)
            throw e
        }
        (cr.query(item, arrayOf(MediaStore.MediaColumns.DISPLAY_NAME), null, null, null)?.use { c -> if (c.moveToFirst()) c.getString(0) else null } ?: name) to item
    }

    @Volatile private var http: okhttp3.OkHttpClient? = null  // 共用 Graph.http 的连接池，但读超时有限（Graph.http 为 WS 设成了 0）
    private fun httpFor(g: Graph) = http ?: g.http.newBuilder().readTimeout(60, TimeUnit.SECONDS).build().also { http = it }

    /** 下载：达到阈值且有直连入口的走独立 HTTP 连接（[AuthApi.bulkBases]，带 X-Pam-Bulk、不占聊天那条连接），否则走隧道；断了从 .part 已有的字节续传（Range + If-Range），逐次换路，
     *  只要还在收到字节就一直接着下（[ResumableDownload]：连续没进展 6 次或 30 分钟才放弃） */
    private fun download(g: Graph, info: Info): File {
        val s = g.store.session() ?: throw DownloadException(Reason.Auth, "no session")
        if (!AuthApi.sendsTokenTo(s.coreUrl, info.url)) throw DownloadException(Reason.Other, "foreign host")
        val bases = if (info.url.startsWith("http")) listOf(BulkBase("", false)) else AuthApi.bulkBases(s.coreUrl, info.size)
        val out = cacheFile(g.app, info)
        out.parentFile?.mkdirs()
        val part = File(out.parentFile, out.name + ".part")
        val id = keyOf(info)
        val pinnedSha = info.sha256?.trim()?.lowercase()?.takeIf { it.isNotEmpty() }
        val downloadPath = if (pinnedSha != null) info.url + (if (info.url.contains("?")) "&" else "?") + "sha256=" + pinnedSha else info.url
        var fresh = 0
        while (true) {
            try {
                ResumableDownload.run(httpFor(g), s.accessToken, part, info.size, exact = !info.isSite, url = { i ->
                    if (downloadPath.startsWith("http")) downloadPath else BulkRoute.pick(bases, i).url + downloadPath
                }, direct = { i -> !info.url.startsWith("http") && BulkRoute.pick(bases, i).direct },
                    conn = { i -> !info.url.startsWith("http") && BulkRoute.pick(bases, i).conn }, listener = { done, total, retrying ->
                    val pct = if (total > 0) (done * 100 / total).toInt().coerceIn(0, 100) else 0
                    val now = Progress.Running(pct, done, total, retrying)
                    if (_state.value[id] != now) _state.update { it + (id to now) }
                })
                break
            } catch (e: DownloadException) {
                // 大小对不上：.part 已经丢了，从头再来一次（再不对才报 Size）
                if (e.reason == Reason.Size && fresh++ < 1) continue
                throw e
            }
        }
        if (pinnedSha != null && sha256Of(part) != pinnedSha) {
            part.delete(); out.delete()
            throw DownloadException(Reason.Other, "version hash mismatch")
        }
        out.delete()
        if (!part.renameTo(out)) throw DownloadException(Reason.Other, "rename failed")
        return out
    }

    private fun uri(ctx: Context, f: File): Uri = FileProvider.getUriForFile(ctx, "${ctx.packageName}.fileprovider", f)

    /** 交给系统里能打开这种文件的应用（pptx → WPS / Office）；没有能打开的应用返回 false */
    fun open(ctx: Context, f: File, mime: String): Boolean = try {
        ctx.startActivity(Intent(Intent.ACTION_VIEW).setDataAndType(uri(ctx, f), mime)
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK))
        true
    } catch (_: ActivityNotFoundException) {
        false
    }

    fun share(ctx: Context, f: File, mime: String, chooserTitle: String) {
        val u = uri(ctx, f)
        val send = Intent(Intent.ACTION_SEND).setType(mime).putExtra(Intent.EXTRA_STREAM, u)
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION).also { it.clipData = ClipData.newRawUri(f.name, u) }
        ctx.startActivity(Intent.createChooser(send, chooserTitle).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    }

    /**
     * 非 2xx 的回应 → 该抛的 [DownloadException]：401 / 403 的判定只走 [ApiError] 一处（getBytes 与 getHead 共用）。
     * 403 带着 Core 给的码（fence_denied / role_insufficient …）出去，界面按码说那一句话；取不到码就是 null（通用句）。
     * peekBody：错误体只有几十字节，读一份副本，原来的 r 还要用。
     */
    private fun failOf(r: Response): DownloadException {
        val code = ApiError.codeOfJson(runCatching { r.peekBody(ApiError.MAX_ERROR_BODY.toLong()).string() }.getOrNull())
        return when (ApiError.classify(r.code, code)) {
            ApiFailure.AuthN -> DownloadException(Reason.Auth, "HTTP ${r.code}", code)
            ApiFailure.AuthZ -> DownloadException(Reason.Denied, "HTTP ${r.code}", code)
            ApiFailure.Other -> when (r.code) {
                404 -> DownloadException(Reason.Gone, "HTTP 404", code)
                else -> DownloadException(Reason.Other, "HTTP ${r.code}", code)
            }
        }
    }

    /** 小文件直接取回字节（预览页 HTML、缩略图）：带令牌，不进下载缓存、不显示进度。失败抛 [DownloadException] / IOException */
    suspend fun getBytes(g: Graph, path: String): ByteArray = withContext(Dispatchers.IO) {
        val s = g.store.session() ?: throw DownloadException(Reason.Auth, "no session")
        val t = AuthedUrl.of(path, s.coreUrl)
        httpFor(g).newCall(Request.Builder().url(t.url).authed(t, s.accessToken).build()).await { r -> // 离开预览页即断开（OkHttpAwait）
            if (!r.isSuccessful) throw failOf(r)
            r.body?.bytes() ?: throw DownloadException(Reason.Other, "empty body")
        }
    }

    /** 取开头最多 limit 字节（Range），返回 (字节, 总大小)；预览页看用户发的文本文件（media-file-render MFR-03），不整份读进内存 */
    suspend fun getHead(g: Graph, path: String, limit: Int): Pair<ByteArray, Long> = withContext(Dispatchers.IO) {
        val s = g.store.session() ?: throw DownloadException(Reason.Auth, "no session")
        val t = AuthedUrl.of(path, s.coreUrl)
        httpFor(g).newCall(Request.Builder().url(t.url).authed(t, s.accessToken).header("Range", "bytes=0-${limit - 1}").build()).await { r ->
            if (!r.isSuccessful) throw failOf(r)
            val body = r.body ?: throw DownloadException(Reason.Other, "empty body")
            val total = r.header("Content-Range")?.substringAfterLast('/')?.toLongOrNull() ?: body.contentLength()
            val bytes = body.byteStream().use { inp ->  // readNBytes 要 API 33
                val buf = java.io.ByteArrayOutputStream(); val b = ByteArray(64 * 1024)
                while (buf.size() < limit) { val n = inp.read(b, 0, minOf(b.size, limit - buf.size())); if (n < 0) break; buf.write(b, 0, n) }
                buf.toByteArray()
            }
            bytes to (if (total > 0) total else bytes.size.toLong())
        }
    }

    /** 存进系统“下载”目录；返回保存的文件名 */
    suspend fun saveToDownloads(ctx: Context, f: File, mime: String): String = saveToDownloadsUri(ctx, f, mime).first

    /** 存进系统“下载”目录（MediaStore，Android 10+ 不需要存储权限）；返回 (保存的文件名, MediaStore uri)，snackbar 的“打开”用 uri（media-file-packages MF-12） */
    suspend fun saveToDownloadsUri(ctx: Context, f: File, mime: String): Pair<String, Uri> = withContext(Dispatchers.IO) {
        val cr = ctx.contentResolver
        val values = ContentValues().apply {
            put(MediaStore.Downloads.DISPLAY_NAME, f.name)
            put(MediaStore.Downloads.MIME_TYPE, mime)
            put(MediaStore.Downloads.IS_PENDING, 1)
        }
        val item = cr.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values) ?: throw IOException("MediaStore insert failed")
        try {
            cr.openOutputStream(item)?.use { o -> f.inputStream().use { it.copyTo(o) } } ?: throw IOException("no output stream")
            cr.update(item, ContentValues().apply { put(MediaStore.Downloads.IS_PENDING, 0) }, null, null)
        } catch (e: Exception) {
            cr.delete(item, null, null)
            throw e
        }
        (cr.query(item, arrayOf(MediaStore.Downloads.DISPLAY_NAME), null, null, null)?.use { c -> if (c.moveToFirst()) c.getString(0) else null } ?: f.name) to item
    }

    /** 图片存进相册（MediaStore.Images，Pictures/Familiar，Android 10+ 不需要权限，media-images M4）；name 已带真实后缀，mime 是嗅探出的真实类型 */
    suspend fun saveToPictures(ctx: Context, f: File, name: String, mime: String): String = withContext(Dispatchers.IO) {
        val cr = ctx.contentResolver
        val values = ContentValues().apply {
            put(MediaStore.Images.Media.DISPLAY_NAME, safeName(name))
            put(MediaStore.Images.Media.MIME_TYPE, mime)
            put(MediaStore.Images.Media.RELATIVE_PATH, "Pictures/Familiar")
            put(MediaStore.Images.Media.IS_PENDING, 1)
        }
        val item = cr.insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, values) ?: throw IOException("MediaStore insert failed")
        try {
            cr.openOutputStream(item)?.use { o -> f.inputStream().use { it.copyTo(o) } } ?: throw IOException("no output stream")
            cr.update(item, ContentValues().apply { put(MediaStore.Images.Media.IS_PENDING, 0) }, null, null)
        } catch (e: Exception) {
            cr.delete(item, null, null)
            throw e
        }
        name
    }
}

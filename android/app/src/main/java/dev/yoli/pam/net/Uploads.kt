// 输入框附件（chat-composer §2.3）：选中即上传，一律走续传会话 POST /v1/uploads → PUT …?offset=（ContentResolver 流式读，带进度；整传 POST /v1/files 已删），
// 按会话草稿放在内存里（切会话保留、App 重启丢）；大图先缩到总像素 ≤400 万、长边 ≤8192（带透明存 PNG，否则 JPEG；GIF 不动；HEIC/AVIF/BMP 一律转）；单个 ≤4 GB、每条 ≤10 个；
// 离线时标「等待上传」，连上自动传。用法：Uploads.add(g, key, uris) { 提示 }；Uploads.drafts 观察；Uploads.take(key) 发送时取走已传完的（没传上去的留在草稿）。
// 粘贴的内容复制在 cache/files/pasted/ 下：移除、发送后删，App 启动后第一次用到时清掉上次留下的。
package dev.yoli.pam.net

import android.graphics.Bitmap
import android.graphics.ImageDecoder
import android.net.Uri
import android.os.Build
import android.provider.OpenableColumns
import dev.yoli.pam.Graph
import dev.yoli.pam.R
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import okhttp3.MediaType
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import dev.yoli.pam.net.BulkRoute.on
import okio.BufferedSink
import java.io.ByteArrayOutputStream
import java.util.concurrent.TimeUnit

object Uploads {
    const val MAX_BYTES = 4L * 1024 * 1024 * 1024
    const val MAX_COUNT = 10
    // 缩图（media-images M2）：总像素 ≤ 400 万、长边 ≤ 8192（长截图不再缩成一条）；带透明存 PNG，不透明转 JPEG 90
    private const val MAX_PIXELS = 4_000_000f
    private const val MAX_EDGE = 8192f
    private val SHRINK = buildSet { addAll(listOf("image/png", "image/jpeg", "image/webp", "image/heic", "image/heif", "image/bmp", "image/x-ms-bmp")); if (Build.VERSION.SDK_INT >= 31) add("image/avif") }
    private val CONVERT = SHRINK - setOf("image/png", "image/jpeg", "image/webp") // Core 不收为图片的：一律转

    /** Core 返回的附件（chat.stream items / chat.history attachments 同形） */
    data class Attachment(val fileId: String, val name: String, val mime: String, val size: Long, val kind: String, val url: String,
                          val width: Int? = null, val height: Int? = null, // 图片宽高（Core 读文件头给，media-images M3）
                          /** Core 给的整条附件（type、pages、preview_url、thumb_url、files、mtime，media-file-packages MF-10）；本地刚上传的没有 */
                          val raw: kotlinx.serialization.json.JsonObject? = null)
    /** Preparing = 粘贴的内容还在复制到本地（不上传、不能发送） */
    enum class Status { Preparing, Waiting, Uploading, Done, Error }
    data class Draft(
        val id: String, val uri: Uri, val name: String, val size: Long, val mime: String, val kind: String,
        val status: Status = Status.Waiting, val progress: Float = 0f, val att: Attachment? = null, val err: String? = null,
        val local: java.io.File? = null, // 粘贴复制出的本地目录，移除 / 发送后删
        val uploadId: String? = null, // 分块续传的会话：重试时从 Core 已收到的字节接着传
    )

    private val _drafts = MutableStateFlow<Map<String, List<Draft>>>(emptyMap())
    val drafts: StateFlow<Map<String, List<Draft>>> = _drafts
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var seq = 0L
    @Volatile private var watching = false
    @Volatile private var http: okhttp3.OkHttpClient? = null
    @Volatile private var graph: Graph? = null // watch 时记下：remove 通知 Core 丢掉半截分块上传要用

    private fun online(g: Graph) = g.client.state.value is ConnState.Connected
    private fun patch(k: String, id: String, f: (Draft) -> Draft) = _drafts.update { m -> m + (k to m[k].orEmpty().map { if (it.id == id) f(it) else it }) }

    /** 大小查不到（provider 的 SIZE 为 null / 查询失败）的 uri：不能把 size=-1 发给 Core（会被当超限 413），要先复制到本地数出真实大小。
     *  add / addPasted 共用这一处判定与处理（copyPasted）。 */
    internal fun sizeUnknown(size: Long) = size < 0

    /** 加入附件（相册 / 文件选择器 / 分享 / 导入的统一入口）；已知大小的当场入列，大小未知的走 addPasted 的复制路径。
     *  超限 / 太多的提示经 done 回调（调用方 snackbar 显示），没有提示时不回调。 */
    fun add(g: Graph, k: String, uris: List<Uri>, done: (String) -> Unit) {
        watch(g)
        var note: String? = null
        val cur = _drafts.value[k].orEmpty()
        var room = MAX_COUNT - cur.size
        val fresh = mutableListOf<Draft>()
        val unknown = mutableListOf<Uri>()
        for (u in uris) {
            val (name, size) = meta(g, u)
            if (sizeUnknown(size)) { unknown += u; continue }
            val mime = g.app.contentResolver.getType(u) ?: FileTransfer.mimeOf(name.substringAfterLast('.', "").lowercase())
            if (size > MAX_BYTES) { note = tr(R.string.cc_too_large); continue }
            if (room <= 0) { note = tr(R.string.cc_too_many); break }
            room--
            fresh += Draft("d${seq++}", u, name, size, mime, kindOf(mime))
        }
        if (fresh.isNotEmpty()) {
            _drafts.update { it + (k to cur + fresh) }
            if (online(g)) fresh.forEach { upload(g, k, it.id) }
        }
        note?.let(done)
        if (unknown.isNotEmpty()) addPasted(g, k, unknown, null, done)
    }

    /** 粘贴 / 输入法插入的内容：先在附件条放「正在读取」占位（主线程只做这一步，不碰 provider），
     *  再到 IO 里查名称、打开流、复制进 cache/files/pasted/（边复制边数，超过 4 GB 立刻停），换成自家 FileProvider 地址后上传。
     *  keep：输入法插图的读权限挂在 TransferableContent 上，复制完之前留着引用，免得被回收后权限撤销。
     *  done 在主线程回调提示（超限 / 没粘贴上 / 太多），没有提示时不回调。 */
    fun addPasted(g: Graph, k: String, uris: List<Uri>, keep: Any? = null, done: (String) -> Unit) {
        watch(g)
        val room = MAX_COUNT - _drafts.value[k].orEmpty().size
        val slots = uris.take(room.coerceAtLeast(0)).map { u -> Draft("d${seq++}", u, tr(R.string.cc_file), -1, "", "file", Status.Preparing) }
        val over = uris.size > slots.size
        if (slots.isNotEmpty()) _drafts.update { m -> m + (k to m[k].orEmpty() + slots) }
        if (slots.isEmpty()) { done(tr(R.string.cc_too_many)); return }
        scope.launch {
            var note: String? = if (over) tr(R.string.cc_too_many) else null
            for (d in slots) {
                val r = runCatching { copyPasted(g, d.uri) }.getOrNull()
                val f = r?.second
                if (r == null || f == null || f.length() > MAX_BYTES) {
                    f?.parentFile?.deleteRecursively()
                    _drafts.update { m -> m + (k to m[k].orEmpty().filterNot { it.id == d.id }) }
                    note = if (r == null) tr(R.string.cc_paste_failed) else tr(R.string.cc_too_large)
                    continue
                }
                val mime = r.first
                val uri = androidx.core.content.FileProvider.getUriForFile(g.app, "${g.app.packageName}.fileprovider", f)
                patch(k, d.id) { it.copy(uri = uri, name = f.name, size = f.length(), mime = mime, kind = kindOf(mime), status = Status.Waiting, local = f.parentFile) }
                if (_drafts.value[k]?.any { it.id == d.id } != true) { f.parentFile?.deleteRecursively(); continue } // 复制期间被移除
                if (online(g)) upload(g, k, d.id)
            }
            keep.hashCode() // 读完才放开引用
            note?.let { n -> kotlinx.coroutines.withContext(Dispatchers.Main) { done(n) } }
        }
    }

    /** 一大段文字当 txt 附件（粘贴 / 分享进来的长文，ui/LongText.kt）：写进 cache/files/pasted/ 再走同一条上传；超限 / 太多时回调提示 */
    fun addText(g: Graph, k: String, name: String, text: String, done: (String) -> Unit = {}) {
        watch(g)
        if (_drafts.value[k].orEmpty().size >= MAX_COUNT) { done(tr(R.string.cc_too_many)); return }
        val d = Draft("d${seq++}", Uri.EMPTY, name, -1, "text/plain", "file", Status.Preparing)
        _drafts.update { m -> m + (k to m[k].orEmpty() + d) }
        scope.launch {
            val f = runCatching {
                java.io.File(java.io.File(pastedRoot(g), "p${System.nanoTime()}").apply { mkdirs() }, name).apply { writeText(text) }
            }.getOrNull()
            if (f == null) {
                _drafts.update { m -> m + (k to m[k].orEmpty().filterNot { it.id == d.id }) }
                kotlinx.coroutines.withContext(Dispatchers.Main) { done(tr(R.string.cc_paste_failed)) }
                return@launch
            }
            val uri = androidx.core.content.FileProvider.getUriForFile(g.app, "${g.app.packageName}.fileprovider", f)
            patch(k, d.id) { it.copy(uri = uri, size = f.length(), status = Status.Waiting, local = f.parentFile) }
            if (_drafts.value[k]?.any { it.id == d.id } != true) { f.parentFile?.deleteRecursively(); return@launch }
            if (online(g)) upload(g, k, d.id)
        }
    }

    /** 复制一项粘贴内容；读不了返回 null；已知大小超限时 second 为 null；大小未知时只写到超出 MAX_BYTES 为止（调用方按长度判超限） */
    private fun copyPasted(g: Graph, u: Uri): Pair<String, java.io.File?>? {
        val cr = g.app.contentResolver
        val (name0, size) = meta(g, u)
        val mime = cr.getType(u) ?: FileTransfer.mimeOf(name0.substringAfterLast('.', "").lowercase())
        val name = (if ('.' in name0) name0 else name0 + extOf(mime)).replace(Regex("""[/\\\p{Cntrl}]"""), "_")
        if (size > MAX_BYTES) return mime to null
        val dir = java.io.File(pastedRoot(g), "p${System.nanoTime()}").apply { mkdirs() }
        val f = java.io.File(dir, name)
        val stream = cr.openInputStream(u)
        if (stream == null) { dir.deleteRecursively(); return null }
        try {
            stream.use { input ->
                f.outputStream().use { o ->
                    val buf = ByteArray(64 * 1024); var n = 0L
                    while (true) {
                        val r = input.read(buf); if (r < 0) break
                        o.write(buf, 0, r); n += r
                        if (n > MAX_BYTES) break
                    }
                }
            }
        } catch (e: Exception) { dir.deleteRecursively(); throw e }
        return mime to f
    }

    private fun pastedRoot(g: Graph) = java.io.File(g.app.cacheDir, "files/pasted")
    private fun kindOf(mime: String) = if (Regex("^image/(png|jpeg|webp|gif|heic|heif|bmp|x-ms-bmp)$").matches(mime) || mime == "image/avif" && Build.VERSION.SDK_INT >= 31) "image" else "file"

    private fun extOf(mime: String) = when (mime) {
        "image/png" -> ".png"; "image/jpeg" -> ".jpg"; "image/webp" -> ".webp"; "image/gif" -> ".gif"
        "image/heic" -> ".heic"; "image/heif" -> ".heif"; else -> ""
    }

    fun remove(k: String, id: String) {
        val d0 = _drafts.value[k]?.firstOrNull { it.id == id }
        d0?.local?.let { d -> scope.launch { d.deleteRecursively() } }
        _drafts.update { m -> m + (k to m[k].orEmpty().filterNot { it.id == id }) }
        // 分块上传到一半被移除：告诉 Core 丢掉半截文件（同 web；不等结果，失败也不管，Core 过期也会清）
        val uid = d0?.uploadId
        val g = graph
        if (uid != null && d0.status != Status.Done && g != null) cancelRemote(g, uid)
    }

    /** DELETE /v1/uploads/{id}：鉴权、地址同分块 PUT（Bearer + AuthApi.bulkBases）；一条路网络出错换下一条，HTTP 结果不管 */
    private fun cancelRemote(g: Graph, uid: String) {
        scope.launch {
            val s = g.store.session() ?: return@launch
            val c = http ?: g.http.newBuilder().readTimeout(120, TimeUnit.SECONDS).writeTimeout(120, TimeUnit.SECONDS).build().also { http = it }
            for (b in AuthApi.bulkBases(s.coreUrl)) {
                val sent = runCatching { c.newCall(Request.Builder().on(b, "/v1/uploads/$uid").header("Authorization", "Bearer ${s.accessToken}").delete().build()).execute().close() }.isSuccess
                if (sent) break
            }
        }
    }
    fun retry(g: Graph, k: String, id: String) {
        if (_drafts.value[k]?.firstOrNull { it.id == id }?.status == Status.Preparing) return
        if (online(g)) upload(g, k, id) else patch(k, id) { it.copy(status = Status.Waiting, err = null) }
    }

    /** 已传好的附件放回草稿（编辑排着的消息时带回输入框，T-019）；整份替换 */
    fun restore(k: String, atts: List<Attachment>) = _drafts.update { m ->
        if (atts.isEmpty()) m - k else m + (k to atts.map { a -> Draft(a.fileId, Uri.EMPTY, a.name, a.size, a.mime, a.kind, status = Status.Done, progress = 1f, att = a) })
    }

    /** 丢掉这个键下的附件（离开新旁聊草稿页时用） */
    fun discard(k: String) = _drafts.update { it - k }

    /** 发送时取走已传完的附件；没传上去的（失败 / 未完成）留在草稿里，不静默丢掉，等用户重试或移除（同 web） */
    fun take(k: String): List<Attachment> {
        var sent: List<Draft> = emptyList()
        var out: List<Attachment> = emptyList()
        _drafts.update { m ->
            val (atts, left) = splitSent(m[k].orEmpty(), { it.status }, { it.att })
            out = atts
            sent = m[k].orEmpty() - left.toSet()
            if (left.isEmpty()) m - k else m + (k to left)
        }
        sent.mapNotNull { it.local }.takeIf { it.isNotEmpty() }?.let { l -> scope.launch { l.forEach { it.deleteRecursively() } } } // 已传到云端，本地副本不再要；留下的还要重传，副本保留
        return out
    }

    /** 发送没成功（报告 / 消息提交失败）：把刚取走的已传好附件放回草稿，用户重试时还在，不静默变成「不带附件」 */
    fun putBack(k: String, atts: List<Attachment>) {
        if (atts.isEmpty()) return
        val back = atts.map { a -> Draft(a.fileId, Uri.EMPTY, a.name, a.size, a.mime, a.kind, status = Status.Done, progress = 1f, att = a) }
        _drafts.update { m -> m + (k to mergeBack(m[k].orEmpty(), back) { it.id }) }
    }

    /** 放回（纯逻辑）：放回的排在前面（它们本来就先加），已经在草稿里的同 id 不重复 */
    internal fun <D> mergeBack(cur: List<D>, back: List<D>, id: (D) -> String): List<D> =
        back.filter { b -> cur.none { id(it) == id(b) } } + cur

    /** 发送分拣（纯逻辑）：Done 且有 att 的取走，其余原样留下 */
    internal fun <D> splitSent(list: List<D>, status: (D) -> Status, att: (D) -> Attachment?): Pair<List<Attachment>, List<D>> {
        val out = list.mapNotNull { d -> att(d)?.takeIf { status(d) == Status.Done } }
        return out to list.filterNot { d -> status(d) == Status.Done && att(d) != null }
    }

    /** 输入框能不能发（纯逻辑）：在线、没有正在上传 / 等待 / 读取的、没有传失败的（先重试或移除），且有字或有传完的附件 */
    fun canSend(online: Boolean, text: String, statuses: List<Status>): Boolean =
        online && statuses.none { it == Status.Uploading || it == Status.Waiting || it == Status.Preparing || it == Status.Error } &&
            (text.isNotBlank() || Status.Done in statuses)

    private fun watch(g: Graph) {
        graph = g
        if (watching) return
        watching = true
        val stale = pastedRoot(g).listFiles().orEmpty().toList() // 上次运行留下的粘贴副本（草稿只在内存，重启后没人引用）
        scope.launch { stale.forEach { it.deleteRecursively() } }
        scope.launch {
            g.client.state.collect { st ->
                if (st is ConnState.Connected) for ((k, l) in _drafts.value) l.filter { it.status == Status.Waiting }.forEach { upload(g, k, it.id) }
            }
        }
    }

    private fun meta(g: Graph, u: Uri): Pair<String, Long> = runCatching {
        g.app.contentResolver.query(u, arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE), null, null, null)?.use { c ->
            if (!c.moveToFirst()) null
            else (c.getString(0) ?: u.lastPathSegment ?: tr(R.string.cc_file)) to (if (c.isNull(1)) -1L else c.getLong(1))
        }
    }.getOrNull() ?: ((u.lastPathSegment ?: tr(R.string.cc_file)) to -1L)

    /** 大图缩到总像素 ≤ 400 万、长边 ≤ 8192；HEIC / AVIF / BMP 一律转；带透明存 PNG，否则 JPEG。本来就小的 png/jpeg/webp 原样传；GIF 不动。
     *  返回 (字节, 文件名, mime)，不用改返回 null */
    private fun shrink(g: Graph, d: Draft): Triple<ByteArray, String, String>? {
        if (d.mime !in SHRINK) return null
        return runCatching {
            var big = d.mime in CONVERT
            val bmp = ImageDecoder.decodeBitmap(ImageDecoder.createSource(g.app.contentResolver, d.uri)) { dec, info, _ ->
                val w = info.size.width; val h = info.size.height
                val k = minOf(1f, kotlin.math.sqrt(MAX_PIXELS / (w.toFloat() * h)), MAX_EDGE / maxOf(w, h))
                if (k < 1f) { big = true; dec.setTargetSize((w * k).toInt().coerceAtLeast(1), (h * k).toInt().coerceAtLeast(1)) }
                dec.allocator = ImageDecoder.ALLOCATOR_SOFTWARE
            }
            if (!big) { bmp.recycle(); return null }
            val alpha = d.mime != "image/jpeg" && bmp.hasAlpha()
            val out = ByteArrayOutputStream()
            bmp.compress(if (alpha) Bitmap.CompressFormat.PNG else Bitmap.CompressFormat.JPEG, 90, out); bmp.recycle()
            Triple(out.toByteArray(), d.name.substringBeforeLast('.') + if (alpha) ".png" else ".jpg", if (alpha) "image/png" else "image/jpeg")
        }.getOrNull()
    }

    private fun upload(g: Graph, k: String, id: String) {
        val d0 = _drafts.value[k]?.firstOrNull { it.id == id } ?: return
        if (d0.status == Status.Uploading || d0.status == Status.Done || d0.status == Status.Preparing) return
        patch(k, id) { it.copy(status = Status.Uploading, progress = 0f, err = null) }
        scope.launch {
            dev.yoli.pam.service.WakeHold.enter(g.app) // 上传期间息屏不打盹（service/WakeHold.kt）
            try { uploadNow(g, k, id, d0) } finally { dev.yoli.pam.service.WakeHold.exit() }
        }
    }

    private fun uploadNow(g: Graph, k: String, id: String, d0: Draft) {
        // definitive：太大 / 太多是 Core 明确的答复，不管在不在线都标 Error（原先太大就是这样）；其余掉线时留 Waiting，连上自动再传
        val fail = { msg: String, definitive: Boolean -> patch(k, id) { it.copy(status = if (definitive || online(g)) Status.Error else Status.Waiting, err = msg) } }
        val s = g.store.session() ?: return fail(tr(R.string.cc_upload_failed), false)
        // 图片先缩（小的原样）：缩好的字节在内存里，其余从 ContentResolver 流式读；都走续传会话，断了从 Core 已收到的字节接着传
        val small = if (d0.kind == "image") runCatching { shrink(g, d0) }.getOrNull() else null
        val name = small?.second ?: d0.name
        val mime = small?.third ?: d0.mime
        val size = small?.first?.size?.toLong() ?: d0.size
        runCatching {
            resumable(g, d0.uri, name, size, mime, d0.kind, s.accessToken, AuthApi.bulkBases(s.coreUrl, size), d0.uploadId, sessionId = sessionOf(k), bytes = small?.first,
                alive = { _drafts.value[k]?.any { it.id == id } == true },
                onUploadId = { u -> patch(k, id) { it.copy(uploadId = u) } },
                onProgress = { f -> patch(k, id) { it.copy(progress = f) } })
        }
            .onSuccess { att -> if (att != null && _drafts.value[k]?.any { it.id == id } == true) patch(k, id) { it.copy(status = Status.Done, progress = 1f, att = att, uploadId = null) } }
            .onFailure { e -> fail(failText(e), e is TooLargeErr || e is DiskFullErr) }
    }

    class TooLargeErr : Exception()

    /** Core 那台机器盘满（POST / PUT 回 507 disk_full）：明确告诉用户是空间不够，不按网络错误反复重试 */
    class DiskFullErr : Exception()

    /** 上传失败给用户的话：太大说清楚，其余统一「没传上去」。同时传的太多（429）在 resumable 里原地等着重试，不算失败 */
    internal fun failText(e: Throwable): String = tr(when (e) {
        is TooLargeErr -> R.string.cc_too_large
        is DiskFullErr -> R.string.disk_upload_full
        else -> R.string.cc_upload_failed
    })

    /** 草稿键是旁聊的会话 id 时记到上传上：没发出去就删了这条旁聊，Core 按它把附件一起清掉 */
    fun sessionOf(k: String): String? = k.takeIf { it.startsWith("ses_") }

    /** 续传失败：带着最后的 uploadId，下次传进 resumable 就从 Core 已收到的位置接着传 */
    class ResumableFailed(val uploadId: String?, cause: Throwable) : Exception(cause)

    /**
     * 续传会话上传（聊天附件、云浏览器传文件、相册上传共用，所有上传都走它）：没有会话就 begin；有 uploadId 先问 Core 收到多少再一块块 PUT（8 MB）；
     * [bases] 由 [AuthApi.bulkBases] 按大小给：直连的在前、隧道在后；直连连续两次失败或 TLS 失败 / 超时，同一个会话换回隧道、偏移不归零（[BulkRoute.Failover]）；
     * 一块出错退避后接着传，连续 6 次失败抛 ResumableFailed（带 uploadId，调用方留着下次续）。[bytes] 非空时从内存读（缩好的图），否则从 [uri] 流式读。
     * 每块带 X-Chunk-Sha256；409（offset 对不上）、422（内容校验没过）按 Core 给的 offset 对齐；问 status 时已传满（最后一块到了、响应丢了）直接拿回附件；
     * 404（会话过期）清掉 uploadId 从头来；413 抛 TooLargeErr。alive 返回 false 时通知 Core 丢掉半截、返回 null。阻塞调用，放 IO 线程。
     */
    fun resumable(g: Graph, uri: Uri, name: String, size: Long, mime: String, kind: String, token: String, bases: List<BulkBase>, uploadId: String?, sessionId: String? = null,
                  bytes: ByteArray? = null, alive: () -> Boolean = { true }, onUploadId: (String?) -> Unit = {}, onProgress: (Float) -> Unit = {}): Attachment? {
        val c = http ?: g.http.newBuilder().readTimeout(120, TimeUnit.SECONDS).writeTimeout(120, TimeUnit.SECONDS).build().also { http = it }
        return resumable(c, { bytes?.inputStream() ?: g.app.contentResolver.openInputStream(uri) ?: error("open") },
            name, size, mime, kind, token, bases, uploadId, sessionId, alive, onUploadId, onProgress)
    }

    /** 上传协议与 Android 文件读取分开，调用方仍负责 HTTP 客户端和输入流。 */
    internal fun resumable(c: okhttp3.OkHttpClient, open: () -> java.io.InputStream, name: String, size: Long, mime: String, kind: String,
                           token: String, bases: List<BulkBase>, uploadId: String?, sessionId: String? = null,
                           alive: () -> Boolean = { true }, onUploadId: (String?) -> Unit = {}, onProgress: (Float) -> Unit = {}): Attachment? {
        val json = "application/json".toMediaTypeOrNull()
        if (bases.isEmpty()) throw ResumableFailed(uploadId, IllegalStateException("no upload base")) // 不回落空地址：空列表是调用方的错
        val fo = BulkRoute.Failover(bases)
        fun call(path: String, b: Request.Builder.() -> Unit): okhttp3.Response =
            c.newCall(Request.Builder().on(fo.current, path).header("Authorization", "Bearer $token").apply(b).build()).execute()
        fun att(f: JsonObject) = Attachment(f.str("file_id")!!, f.str("name") ?: name, f.str("mime") ?: mime,
            f.str("size")?.toLongOrNull() ?: size, f.str("kind") ?: kind, f.str("url") ?: "", f.long("width")?.toInt(), f.long("height")?.toInt(), f)
        var uid = uploadId
        try {
            var off = 0L
            var chunk = 8L * 1024 * 1024
            if (uid != null) call("/v1/uploads/$uid") {}.use { r ->
                if (r.isSuccessful) {
                    val o = Json.parseToJsonElement(r.body!!.string()) as JsonObject
                    (o["file"] as? JsonObject)?.let { f -> onUploadId(null); return att(f) }
                    off = o.str("offset")?.toLongOrNull() ?: 0; onProgress((off.toFloat() / size).coerceIn(0f, 1f))
                } else uid = null
            }
            if (uid == null) call("/v1/uploads") { post((if (sessionId != null) dev.yoli.pam.proto.jsonOf("name" to name, "size" to size, "session_id" to sessionId) else dev.yoli.pam.proto.jsonOf("name" to name, "size" to size)).toString().toRequestBody(json)) }.use { r ->
                if (r.code == 413) throw TooLargeErr()
                if (r.code == 507) throw DiskFullErr() // Core 盘满（disk_full）：说清楚，不重试
                if (!r.isSuccessful) error("HTTP ${r.code}")
                val o = Json.parseToJsonElement(r.body!!.string()) as JsonObject
                uid = o.str("upload_id"); chunk = o.str("chunk_size")?.toLongOrNull() ?: chunk
                onUploadId(uid)
            }
            var fails = 0
            var empty = size == 0L // 0 字节：PUT 一个空块就传满
            while (off < size || empty) {
                if (!alive()) { // 被移除：移除前会话可能还没记进草稿（POST 刚回），这里也通知 Core 丢掉
                    runCatching { call("/v1/uploads/$uid") { delete() }.close() }
                    return null
                }
                val start = off
                val len = minOf(chunk, size - start)
                val sum = chunkSha256(open, start, len)
                val body = object : RequestBody() {
                    override fun contentType(): MediaType? = "application/octet-stream".toMediaTypeOrNull()
                    override fun contentLength() = len
                    override fun writeTo(sink: BufferedSink) {
                        open().use { input ->
                            var skip = start
                            while (skip > 0) { val n = input.skip(skip); if (n <= 0) error("skip"); skip -= n }
                            val buf = ByteArray(64 * 1024); var left = len
                            while (left > 0) { val n = input.read(buf, 0, minOf(buf.size.toLong(), left).toInt()); if (n < 0) error("eof"); sink.write(buf, 0, n); left -= n }
                        }
                    }
                }
                try {
                    call("/v1/uploads/$uid?offset=$start") { header("X-Chunk-Sha256", sum); put(body) }.use { r ->
                        val o = runCatching { Json.parseToJsonElement(r.body!!.string()) as JsonObject }.getOrNull()
                        when {
                            r.code == 409 -> { val (o2, f2) = alignAfterConflict(start, o?.str("offset")?.toLongOrNull(), fails); off = o2; fails = f2 }
                            r.code == 422 -> { off = o?.str("offset")?.toLongOrNull() ?: off; if (++fails > 6) error("checksum") }
                            r.code == 404 -> { uid = null; onUploadId(null); error("upload expired") }
                            r.code == 413 -> throw TooLargeErr()
                            r.code == 507 -> throw DiskFullErr() // 同上：空间不够，重传也不会被收
                            // 同时写块的太多（不是网络坏）：等 Retry-After 原地重试同一块，不换路、不算失败（S07-F1）
                            r.code == 429 -> Thread.sleep(BulkRoute.busyWaitMs(r.header("Retry-After")))
                            !r.isSuccessful -> throw java.io.IOException("HTTP ${r.code}")
                            else -> {
                                fails = 0; fo.ok(); empty = false
                                off = o?.str("offset")?.toLongOrNull() ?: (start + len)
                                onProgress((off.toFloat() / size).coerceIn(0f, 1f))
                                (o?.get("file") as? JsonObject)?.let { f -> onUploadId(null); return att(f) }
                            }
                        }
                    }
                } catch (e: java.io.IOException) {
                    if (++fails > 6) throw e
                    if (fo.failed(e)) dev.yoli.pam.diag.AppLog.w("Bulk", "上传这一路失败，同一个会话换下一路继续（偏移 $off）：${e.javaClass.simpleName}")
                    Thread.sleep(1000L * minOf(8, 1 shl (fails - 1)))
                    val st = runCatching { call("/v1/uploads/$uid") {}.use { r -> if (r.isSuccessful) Json.parseToJsonElement(r.body!!.string()) as JsonObject else null } }.getOrNull()
                    (st?.get("file") as? JsonObject)?.let { f -> onUploadId(null); return att(f) } // 最后一块到了、响应丢了
                    off = st?.str("offset")?.toLongOrNull() ?: off
                }
            }
            return null
        } catch (e: Exception) { if (e is TooLargeErr || e is DiskFullErr) throw e; throw ResumableFailed(uid, e) }
    }

    /** 409（偏移对不上）后怎么走：Core 给了和刚才不同的偏移才算真的对齐，之后照它的偏移接着传；没给、或给的还是刚才那个，说明重传同一块也不会被收，
     *  记一次失败，超过 6 次放弃（带 uploadId，下次再续）。原来这条分支不计数，Core 回 409 又不带偏移时会一秒几十次地原地重发。返回 (新偏移, 新失败计数) */
    internal fun alignAfterConflict(start: Long, reported: Long?, fails: Int): Pair<Long, Int> {
        val progressed = reported != null && reported != start
        val f = if (progressed) fails else fails + 1
        if (f > 6) error("offset not aligned")
        return (reported ?: start) to f
    }

    /** 这一块的 SHA-256（十六进制），给 Core 校验块内容 */
    private fun chunkSha256(open: () -> java.io.InputStream, start: Long, len: Long): String {
        val md = java.security.MessageDigest.getInstance("SHA-256")
        open().use { input ->
            var skip = start
            while (skip > 0) { val n = input.skip(skip); if (n <= 0) error("skip"); skip -= n }
            val buf = ByteArray(64 * 1024); var left = len
            while (left > 0) { val n = input.read(buf, 0, minOf(buf.size.toLong(), left).toInt()); if (n < 0) error("eof"); md.update(buf, 0, n); left -= n }
        }
        return hex(md.digest())
    }

    internal fun hex(b: ByteArray): String = b.joinToString("") { "%02x".format(it) }
}

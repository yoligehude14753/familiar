// 读图（画像持续构建第 2 层，docs/design/portrait.md §A）：手机连着 Wi-Fi 且在充电或熄屏时，自己挑一小批图（先截图后照片、先近后远、新增的插最前），
// 端上取文字（ML Kit 随包的中文 + 拉丁识别，照 Mika PhoneOcr）→ 过敏感规则（ImageSensitive，命中的不出设备）→ 缩到长边 1568 的 JPEG 传 Core
// POST /v1/ingest/image → RPC sources.publish 一张图一条观察；进度写在水位里，Core 认了这批才记为已读。
// 每轮读完图接着跑一轮录音和视频（MediaTextReader，同一把锁、同一个周期任务）。
// 用法：App 建 Graph 时 ImageReader.start(app)（排 WorkManager 周期任务、挂接电 / 熄屏广播）；登记节点成功后 ImageReader.kick(app, fresh = true)。
// 两个数据源 android.screenshots / android.pictures 的读取开关在 Core（sources.set），本机不另存；随 Core 的 phone、ingest 模块，关着不读；
// 手机权限页的「相册」开关（DataSources.Source.Photos）关着也不读。
// 规则（分截图 / 照片、挑图顺序、条件、条目与水位的拼法）在 ImageRules；本机已读记录在 ImageSeen（SQLite pam_image_read.db）。
package dev.yoli.pam.node

import android.Manifest
import android.app.Application
import android.content.BroadcastReceiver
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Matrix
import android.hardware.display.DisplayManager
import android.media.ExifInterface
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.BatteryManager
import android.os.PowerManager
import android.provider.MediaStore
import android.view.Display
import androidx.core.content.ContextCompat
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import com.google.mlkit.vision.common.InputImage
import com.google.mlkit.vision.text.Text
import com.google.mlkit.vision.text.TextRecognition
import com.google.mlkit.vision.text.TextRecognizer
import com.google.mlkit.vision.text.chinese.ChineseTextRecognizerOptions
import com.google.mlkit.vision.text.latin.TextRecognizerOptions
import dev.yoli.pam.App
import dev.yoli.pam.Graph
import dev.yoli.pam.diag.AppLog
import dev.yoli.pam.diag.CrashGuard
import dev.yoli.pam.net.AuthApi
import dev.yoli.pam.net.BackgroundPause
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.service.CoreService
import dev.yoli.pam.service.WakeHold
import dev.yoli.pam.ui.ModuleStore
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import java.io.ByteArrayOutputStream
import java.io.Closeable
import java.io.IOException
import java.util.Collections
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException

object ImageReader {
    private const val TAG = "ImageRead"
    private const val PREFS = "pam_node_images"
    /** 读图还随 Core 的数据摄取模块（phone 模块用 DataSources.moduleOn()） */
    private const val INGEST = "ingest"

    /** 同一时刻只跑一轮 */
    private val running = Mutex()
    /** 这个进程里上次登记两个源时报的相册授权（granted / denied）；连上 Core 时清掉，下一轮重登 */
    @Volatile private var registered: String? = null
    @Volatile private var store: ImageSeen? = null
    @Volatile private var http: OkHttpClient? = null
    private var receiver: BroadcastReceiver? = null

    internal fun seen(ctx: Context): ImageSeen = store ?: synchronized(this) { store ?: ImageSeen(ctx).also { store = it } }
    internal fun client(g: Graph): OkHttpClient = http ?: g.http.newBuilder()
        .readTimeout(60, TimeUnit.SECONDS).writeTimeout(60, TimeUnit.SECONDS).build().also { http = it }

    /** App 建 Graph 时调一次：排周期任务；接上电源、熄屏时各触发一轮（这两个广播只发给动态注册的接收器，进程活着才收得到，其余靠周期任务） */
    @Synchronized fun start(app: Application) {
        if (receiver != null) return
        runCatching { ImageReadWorker.schedule(app) }.onFailure { AppLog.w(TAG, "排周期任务失败", it) }
        val r = object : BroadcastReceiver() {
            override fun onReceive(c: Context, i: Intent) { kick(app) }
        }
        val f = IntentFilter().apply { addAction(Intent.ACTION_POWER_CONNECTED); addAction(Intent.ACTION_SCREEN_OFF) }
        runCatching { ContextCompat.registerReceiver(app, r, f, ContextCompat.RECEIVER_NOT_EXPORTED); receiver = r }
            .onFailure { AppLog.w(TAG, "挂接电 / 熄屏广播失败", it) }
    }

    /** 触发一轮（连上 Core、接上电源、熄屏、周期任务、数据源页「立即同步」）。已有一轮在跑、条件不满足、离上一轮不到 10 分钟都直接结束。
     *  fresh：刚连上 Core，两个源重新登记一次；force：用户点了立即同步，不等 10 分钟间隔（Wi-Fi、充电 / 熄屏、电量这些条件照旧）。
     *  返回这一轮的 Job（周期任务等它跑完再交还系统）；安全模式、Graph 没建好返回 null */
    fun kick(ctx: Context, fresh: Boolean = false, force: Boolean = false): Job? {
        if (CrashGuard.safeMode) return null
        val g = runCatching { App.graph }.getOrNull() ?: return null
        if (fresh) registered = null
        return g.scope.launch {
            if (!running.tryLock()) return@launch
            try {
                try { round(g, force) }
                catch (e: CancellationException) { throw e }
                catch (e: Throwable) { AppLog.w(TAG, "这一轮出错", e) }
                try { MediaTextReader.round(g, force, fresh) }
                catch (e: CancellationException) { throw e }
                catch (e: Throwable) { AppLog.w(TAG, "录音和视频这一轮出错", e) }
            } finally { running.unlock() }
        }
    }

    // ---------------- 一轮 ----------------

    private suspend fun round(g: Graph, force: Boolean) {
        val ctx: Context = g.app
        if (g.client.state.value !is ConnState.Connected) return
        if (!DataSources.moduleOn() || ModuleStore.state.value.isOff(INGEST)) return
        // 手机权限页的「相册」开关关着（用户说了相册的事不告诉 Familiar）：图片内容更不读。读取开关本身在 Core，这里只是多一道
        if (!DataSources.enabled(ctx, DataSources.Source.Photos)) return
        if (BackgroundPause.paused) return // 后台总暂停（D14）：图片不传，恢复后周期任务照常接着读
        val session = g.store.session() ?: return
        val sp = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val seen = seen(ctx)
        // 换了 Core（或重新登录到别的账号）：本机已读记录作废，同 DataBackfill.bindOwner
        val owner = session.corePub.ifBlank { session.ownerId }
        if (sp.getString("owner", null) != owner) { seen.clear(null); sp.edit().clear().putString("owner", owner).apply() }

        // 本机先挡两道，挡住的不发任何请求：离上一轮不到 10 分钟；在等的状态已经报过
        val now = System.currentTimeMillis()
        val next = sp.getLong("next", 0L)
        if (!force && now < next && next - now <= ImageRules.GAP_MS) return
        val granted = canRead(ctx)
        val wait = ImageRules.waitFor(granted, sys(ctx))
        if (wait != null && registered != null && sp.getString("wait", null) == wait) return

        WakeHold.during(ctx) { // 熄屏后 CPU 不打盹：取文字、传图中途不被挂起
            try { work(g, session.coreUrl, session.accessToken, wait, granted, now) }
            catch (e: RpcException) { // 不在线、摄取模块关着、旧 Core 不认图片源：过 10 分钟再试
                sp.edit().putLong("next", now + ImageRules.GAP_MS).apply()
                AppLog.i(TAG, "这一轮停在 ${e.code}")
            }
        }
    }

    private class Out(val img: ImageRules.Img, val source: String, val state: Int, val item: JsonObject?)

    private suspend fun work(g: Graph, coreUrl: String, token: String, wait: String?, granted: Boolean, now: Long) {
        val ctx: Context = g.app
        val sp = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val seen = seen(ctx)

        // 1. 登记（幂等）、读开关和水位：只取控制视图（开关 / 水位 / 关着的设备），旧 Core 忽略 control_only 仍回完整行
        val perm = if (granted) "granted" else "denied"
        if (registered != perm) {
            for (s in ImageRules.SOURCES) rpc(g, "sources.register", jsonOf("source" to s, "platform" to "android", "origin_kind" to "image", "permission" to perm, "control_only" to true))
            registered = perm
        }
        val listed = rpc(g, "sources.list", jsonOf("control_only" to true)).objs("sources").associateBy { it.str("source") }
        for (s in ImageRules.SOURCES) {
            val src = listed[s] ?: continue
            // Core 侧水位是 null 而本机有已读记录：换了 Core，清掉重来（A.3 第 5 条）。用户在数据源页删除时 Core 不清水位，不走这里
            if (src.obj("cursor") == null && seen.count(s) > 0) { seen.clear(s); sp.edit().remove("base.$s").apply() }
        }
        val readOn = ImageRules.SOURCES.filter { ImageRules.readOn(listed[it], g.nodeId) }
        if (readOn.isEmpty()) { sp.edit().putLong("next", now + ImageRules.GAP_MS).apply(); return } // 读取都关着：不读，过 10 分钟再看开关

        // 2. 相册里该读的图，分成截图 / 照片
        val all = if (granted) images(ctx).filter(ImageRules::eligible) else emptyList()
        val screens = screens(ctx)
        val cams = seen.cameras()
        val (shots, pics) = all.partition { i ->
            ImageRules.isScreenshot(i, screens) { id -> cams[id] ?: (exif(ctx, id)?.camera == true).also { seen.setCamera(id, it) } }
        }
        val bySource = mapOf(ImageRules.SHOTS to shots, ImageRules.PICS to pics)
        val states = seen.states()

        // 3. 条件不满足：空 items 报一次水位（state=waiting），同一个状态只报一次
        if (wait != null) {
            for (s in readOn) {
                val old = listed[s]?.obj("cursor")
                if (old?.str("state") == "waiting" && old.str("wait") == wait) continue
                val st = if (granted) ImageRules.stats(bySource.getValue(s), states) else ImageRules.statsOf(old)
                publish(g, s, emptyList(), ImageRules.cursor(st, "waiting", wait, System.currentTimeMillis()))
            }
            sp.edit().putString("wait", wait).apply()
            return
        }
        sp.edit().remove("wait").putLong("next", now + ImageRules.GAP_MS).apply()

        // 4. 挑这一轮的图，逐张：取文字 → 敏感的不出设备 → 缩图传 Core
        fun base(s: String): Long = if (s !in readOn) now else sp.getLong("base.$s", 0L).takeIf { it > 0 } ?: now.also { sp.edit().putLong("base.$s", it).apply() }
        val queue = ImageRules.pick(
            if (ImageRules.SHOTS in readOn) shots.filter { it.id !in states } else emptyList(),
            if (ImageRules.PICS in readOn) pics.filter { it.id !in states } else emptyList(),
            base(ImageRules.SHOTS), base(ImageRules.PICS),
        )
        val bases = AuthApi.bulkBases(coreUrl).map { it.url } // /v1/ingest/images 缩过的小图：原来的路
        val mediaLoc = ContextCompat.checkSelfPermission(ctx, Manifest.permission.ACCESS_MEDIA_LOCATION) == PackageManager.PERMISSION_GRANTED
        val out = mutableListOf<Out>()
        val broken = mutableListOf<Pair<ImageRules.Img, String>>() // 取文字出错的
        val off = mutableSetOf<String>() // 传图时 Core 回「读取已关」的源
        var textOk = 0
        var ocr: ImageOcr? = null
        try {
            for ((img, source) in queue) {
                if (source in off) continue
                // 中途条件变了（亮屏又没充电、Wi-Fi 断了、掉线）就停，剩下的下轮再来
                if (g.client.state.value !is ConnState.Connected || ImageRules.waitFor(canRead(ctx), sys(ctx)) != null || BackgroundPause.paused) break
                val p = try {
                    prepare(ctx, img.id, ocr ?: ImageOcr(ctx).also { ocr = it })
                } catch (e: CancellationException) { throw e } catch (e: Throwable) {
                    AppLog.w(TAG, "取文字出错", e); broken += img to source; continue
                }
                if (p == null) { out += Out(img, source, ImageRules.UNREADABLE, null); continue }
                textOk++
                if (p.jpeg == null) { out += Out(img, source, ImageRules.SENSITIVE, null); continue }
                if (ImageRules.tooLong(p.width, p.height)) { // 长图不传图：有字就只报文字，没字就当读不了
                    out += if (p.text.isBlank()) Out(img, source, ImageRules.UNREADABLE, null)
                    else Out(img, source, ImageRules.READ, ImageRules.item(img, source, p.text, null, p.width, p.height, null, ImageRules.file(img, p.exifAt)))
                    continue
                }
                val (code, ref) = upload(g, bases, token, source, img.id, p.jpeg)
                if (code == 409) { off += source; continue } // 这个源的读取关了：停读
                if (code != 200 && code != 413) break // 网络不通或 Core 出错：这一轮停，这张不记已读
                val place = if (source == ImageRules.PICS && mediaLoc) MediaRows.location(ctx, img.id, false)?.let { (a, b) -> ImageRules.place(a, b) } else null
                out += Out(img, source, ImageRules.READ, ImageRules.item(img, source, p.text, ref, p.width, p.height, place, ImageRules.file(img, p.exifAt))) // 413：只报文字，不带 raw_ref
            }
        } finally { ocr?.close() }
        // 同一轮里别的图取得出文字，说明是这几张图自己的问题：记成读不了，免得每轮都卡在它们上；全都出错（识别库起不来）就不记，下轮再试
        if (textOk > 0) broken.forEach { (i, s) -> out += Out(i, s, ImageRules.UNREADABLE, null) }

        // 5. 上报：每个源一批，带新水位；Core 回的水位就是发出去的那份才算收下（回旧水位 = 读取关了），收下了才记已读
        var left = 0
        for (s in readOn) {
            if (s in off) continue
            val mine = out.filter { it.source == s }
            val st = ImageRules.stats(bySource.getValue(s), states + mine.associate { it.img.id to it.state })
            left += st.total - st.done
            val cur = ImageRules.cursor(st, ImageRules.readState(st), null, System.currentTimeMillis())
            if (mine.isEmpty() && ImageRules.sameProgress(listed[s]?.obj("cursor"), cur)) continue
            if (publish(g, s, mine.mapNotNull { it.item }, cur)) seen.mark(s, mine.map { it.img.id to it.state })
        }
        AppLog.i(TAG, "这一轮：上报 ${out.count { it.state == ImageRules.READ }} 张，敏感跳过 ${out.count { it.state == ImageRules.SENSITIVE }}，" +
            "读不了 ${out.count { it.state == ImageRules.UNREADABLE }}，还剩 $left")
        if (left > 0) runCatching { ImageReadWorker.enqueueNext(ctx) } // 还有没读的：10 分钟后条件满足时接着读，不等周期任务
    }

    private suspend fun rpc(g: Graph, method: String, params: JsonObject, timeoutMs: Long = 15_000): JsonObject =
        g.client.request(method, params, timeoutMs = timeoutMs, waitConnectedMs = 0)

    /** 上报一批（可以是空批，只推水位）。返回 Core 是否收下 */
    private suspend fun publish(g: Graph, source: String, items: List<JsonObject>, cursor: JsonObject): Boolean =
        rpc(g, "sources.publish", jsonOf("source" to source, "device_id" to g.nodeId, "items" to JsonArray(items), "cursor" to cursor), 30_000)
            .obj("cursor")?.str("at") == cursor.str("at")

    /** 缩图传 Core 原始仓：返回 (HTTP 状态码, raw_ref)。一条路网络出错换下一条（照 photos.upload）；都不通返回 0 */
    private fun upload(g: Graph, bases: List<String>, token: String, source: String, id: Long, jpeg: ByteArray): Pair<Int, String?> {
        val body = jpeg.toRequestBody("image/jpeg".toMediaType())
        for (base in bases) {
            val req = Request.Builder().url("$base/v1/ingest/image?source=$source&name=$id").header("Authorization", "Bearer $token").post(body).build()
            val r = try { client(g).newCall(req).execute() } catch (e: IOException) { AppLog.w(TAG, "传图没通", e); continue }
            r.use {
                if (it.code == 200) return 200 to (runCatching { (Json.parseToJsonElement(it.body!!.string()) as JsonObject).str("raw_ref") }.getOrNull() ?: "raw:$source/$id.jpg")
                if (it.code == 404) registered = null // 源没登记（Core 换过数据）：下一轮重登
                if (it.code != 409 && it.code != 413) AppLog.w(TAG, "传图 HTTP ${it.code}")
                return it.code to null
            }
        }
        return 0 to null
    }

    // ---------------- 一张图 ----------------

    /** jpeg == null：文字命中敏感规则，这张图不出设备（text 也不带出来） */
    private class Prepared(val text: String, val jpeg: ByteArray?, val width: Int, val height: Int, val exifAt: Long? = null)

    /** 解码（像素数压到 OCR_MAX_PIXELS 以内）→ 取文字 → 过敏感规则 → 缩图。解不开、长边不足 320 返回 null；取文字出错抛异常 */
    private suspend fun prepare(ctx: Context, id: Long, ocr: ImageOcr): Prepared? {
        val cr = ctx.contentResolver
        val uri = MediaRows.uri(id, false)
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        runCatching { cr.openInputStream(uri)?.use { BitmapFactory.decodeStream(it, null, bounds) } }
        if (bounds.outWidth <= 0 || bounds.outHeight <= 0 || maxOf(bounds.outWidth, bounds.outHeight) < ImageRules.MIN_EDGE) return null
        val ex = exif(ctx, id)
        val rotation = ex?.rotation ?: 0
        val opts = BitmapFactory.Options().apply { inSampleSize = ImageRules.sampleFor(bounds.outWidth, bounds.outHeight) }
        val bmp = runCatching { cr.openInputStream(uri)?.use { BitmapFactory.decodeStream(it, null, opts) } }.getOrNull() ?: return null
        try {
            val text = ocr.read(bmp, rotation)
            val turned = rotation % 180 != 0
            val w = if (turned) bounds.outHeight else bounds.outWidth
            val h = if (turned) bounds.outWidth else bounds.outHeight
            if (ImageSensitive.hit(text) != null) return Prepared("", null, w, h)
            return Prepared(text, jpeg(bmp, rotation), w, h, ex?.at)
        } finally { bmp.recycle() }
    }

    /** 缩到长边不超过 1568、按 EXIF 摆正、透明底铺白，压成 JPEG 质量 70；超过 3 MB 再降质量 */
    private fun jpeg(src: Bitmap, rotation: Int): ByteArray {
        val (w, h) = ImageRules.fit(src.width, src.height)
        val m = Matrix().apply { setScale(w / src.width.toFloat(), h / src.height.toFloat()); if (rotation != 0) postRotate(rotation.toFloat()) }
        val turned = Bitmap.createBitmap(src, 0, 0, src.width, src.height, m, true)
        val flat = if (!turned.hasAlpha()) turned else Bitmap.createBitmap(turned.width, turned.height, Bitmap.Config.ARGB_8888).also {
            Canvas(it).apply { drawColor(Color.WHITE); drawBitmap(turned, 0f, 0f, null) }
        }
        try {
            var q = ImageRules.JPEG_QUALITY
            while (true) {
                val bytes = ByteArrayOutputStream().also { flat.compress(Bitmap.CompressFormat.JPEG, q, it) }.toByteArray()
                if (bytes.size <= ImageRules.MAX_BYTES || q <= 25) return bytes
                q -= 15
            }
        } finally {
            if (flat !== turned) flat.recycle()
            if (turned !== src) turned.recycle()
        }
    }

    /** at：EXIF 里相机记的拍摄时间（毫秒，没有 null；截图、PNG 一般没有） */
    private class Exif(val rotation: Int, val camera: Boolean, val at: Long? = null)

    /** 摆正要转多少度、有没有相机厂商 / 机型；读不出（PNG 没有 EXIF、文件打不开）返回 null */
    private fun exif(ctx: Context, id: Long): Exif? = runCatching {
        ctx.contentResolver.openInputStream(MediaRows.uri(id, false))?.use { s ->
            val e = ExifInterface(s)
            Exif(ImageRules.rotationOf(e.getAttributeInt(ExifInterface.TAG_ORIENTATION, 0)),
                !e.getAttribute(ExifInterface.TAG_MAKE).isNullOrBlank() || !e.getAttribute(ExifInterface.TAG_MODEL).isNullOrBlank(),
                ImageRules.exifMillis(e.getAttribute(ExifInterface.TAG_DATETIME_ORIGINAL), e.getAttribute("OffsetTimeOriginal")))
        }
    }.getOrNull()

    // ---------------- 读系统 ----------------

    /** 相册里的图片读不读得到。不用 MediaRows.granted：只给了「视频」那一项时它也算授权了，可图片一张都查不到，会被当成「这个源没有图」 */
    private fun canRead(ctx: Context): Boolean = MediaRows.reach(ctx).images != MediaRows.Reach.NONE

    private val COLS = arrayOf(
        MediaStore.MediaColumns._ID, MediaStore.MediaColumns.DISPLAY_NAME, MediaStore.MediaColumns.MIME_TYPE, MediaStore.MediaColumns.RELATIVE_PATH,
        MediaStore.MediaColumns.BUCKET_DISPLAY_NAME, MediaStore.MediaColumns.WIDTH, MediaStore.MediaColumns.HEIGHT,
        MediaStore.MediaColumns.DATE_TAKEN, MediaStore.MediaColumns.DATE_ADDED,
        MediaStore.MediaColumns.DATE_MODIFIED, MediaStore.MediaColumns.SIZE,
    )

    /** 相册里全部图片（不含视频；还在写入的、回收站里的系统默认不给） */
    private fun images(ctx: Context): List<ImageRules.Img> {
        val out = ArrayList<ImageRules.Img>()
        ctx.contentResolver.query(MediaRows.FILES, COLS, MediaRows.mediaClause("image"), null, null)?.use { c ->
            while (c.moveToNext()) {
                val added = c.getLong(8) * 1000
                out += ImageRules.Img(
                    c.getLong(0), c.getString(1) ?: "", c.getString(2), c.getString(3), c.getString(4), c.getInt(5), c.getInt(6),
                    if (c.isNull(7) || c.getLong(7) <= 0) added else c.getLong(7), added,
                    takenRaw = if (c.isNull(7)) 0L else c.getLong(7).coerceAtLeast(0L), modified = c.getLong(9) * 1000, bytes = c.getLong(10),
                )
            }
        }
        return out
    }

    /** 这台设备屏幕的像素尺寸（各显示模式，有的手机能切分辨率） */
    private fun screens(ctx: Context): List<Pair<Int, Int>> = runCatching {
        ctx.getSystemService(DisplayManager::class.java).getDisplay(Display.DEFAULT_DISPLAY).supportedModes
            .map { it.physicalWidth to it.physicalHeight }.distinct()
    }.getOrDefault(emptyList())

    internal fun sys(ctx: Context): ImageRules.Sys {
        val cm = ctx.getSystemService(ConnectivityManager::class.java)
        val caps = runCatching { cm.getNetworkCapabilities(cm.activeNetwork) }.getOrNull()
        val b = runCatching { ctx.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED)) }.getOrNull()
        val level = b?.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) ?: -1
        val scale = b?.getIntExtra(BatteryManager.EXTRA_SCALE, 100) ?: 100
        return ImageRules.Sys(
            wifi = caps != null && caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) && caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_METERED),
            charging = (b?.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) ?: 0) != 0,
            screenOff = !ctx.getSystemService(PowerManager::class.java).isInteractive,
            battery = if (level >= 0 && scale > 0) level * 100 / scale else -1,
        )
    }
}

/** ML Kit 不随进程启动初始化（清单里去掉了 MlKitInitProvider：开机被拉起时少一次主线程上的组件扫描），建识别器 / 标注器前调 */
internal fun ensureMlKit(ctx: Context) { com.google.mlkit.common.sdkinternal.MlKitContext.initializeIfNeeded(ctx.applicationContext) }

/** 中文、拉丁两套随包模型在本机识别同一张图，取文字多的那份；两套都出错抛异常（不当成没字）。做法照 Mika PhoneOcr；
 *  一轮建一次、读完关掉（模型不常驻内存）。调用方在 read 返回后才能回收位图 */
internal class ImageOcr(ctx: Context) : Closeable {
    private val recognizers: List<TextRecognizer> = ensureMlKit(ctx).let { listOf(
        TextRecognition.getClient(ChineseTextRecognizerOptions.Builder().build()),
        TextRecognition.getClient(TextRecognizerOptions.DEFAULT_OPTIONS),
    ) }

    /** rotation：EXIF 要求顺时针转多少度才摆正（0 / 90 / 180 / 270） */
    suspend fun read(bitmap: Bitmap, rotation: Int): String {
        val image = InputImage.fromBitmap(bitmap, rotation)
        return suspendCancellableCoroutine { continuation ->
            val remaining = AtomicInteger(recognizers.size)
            val texts = Collections.synchronizedList(mutableListOf<String>())

            fun finish(result: Text?) {
                if (result != null) texts += ImageRules.joinLines(result.textBlocks.flatMap { block -> block.lines.map { it.text } })
                if (remaining.decrementAndGet() == 0 && continuation.isActive) {
                    val done = texts.toList()
                    if (done.isEmpty()) continuation.resumeWithException(IllegalStateException("text recognition failed"))
                    else continuation.resume(done.reduce(ImageRules::richer))
                }
            }

            for (recognizer in recognizers) try {
                recognizer.process(image).addOnCompleteListener { done ->
                    if (!done.isSuccessful) AppLog.w("ImageRead", "一套识别出错", done.exception)
                    finish(if (done.isSuccessful) done.result else null)
                }
            } catch (e: Exception) {
                AppLog.w("ImageRead", "一套识别出错", e)
                finish(null)
            }
        }
    }

    override fun close() { recognizers.forEach { r -> runCatching { r.close() } } }
}

/** 本机已读记录：哪些图读过（一张一行：已上报 / 因敏感跳过 / 读不了）；另缓存「屏幕尺寸的图有没有相机信息」（分截图用，免得每轮重读 EXIF） */
class ImageSeen(ctx: Context) : SQLiteOpenHelper(ctx.applicationContext, "pam_image_read.db", null, 1) {
    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL("CREATE TABLE seen(id INTEGER PRIMARY KEY, source TEXT NOT NULL, state INTEGER NOT NULL)")
        db.execSQL("CREATE TABLE camera(id INTEGER PRIMARY KEY, has INTEGER NOT NULL)")
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) {}

    /** 图 id（MediaStore _ID）→ 状态（ImageRules.READ / SENSITIVE / UNREADABLE） */
    @Synchronized fun states(): Map<Long, Int> = readableDatabase.rawQuery("SELECT id, state FROM seen", null).use { c ->
        HashMap<Long, Int>(c.count * 2).apply { while (c.moveToNext()) put(c.getLong(0), c.getInt(1)) }
    }

    @Synchronized fun mark(source: String, rows: List<Pair<Long, Int>>) {
        if (rows.isEmpty()) return
        val db = writableDatabase
        db.beginTransaction()
        try {
            for ((id, state) in rows) db.insertWithOnConflict("seen", null,
                ContentValues().apply { put("id", id); put("source", source); put("state", state) }, SQLiteDatabase.CONFLICT_REPLACE)
            db.setTransactionSuccessful()
        } finally { db.endTransaction() }
    }

    @Synchronized fun count(source: String): Int =
        readableDatabase.rawQuery("SELECT COUNT(*) FROM seen WHERE source=?", arrayOf(source)).use { c -> if (c.moveToFirst()) c.getInt(0) else 0 }

    /** 清掉一个源的已读记录（source = null 全清） */
    @Synchronized fun clear(source: String?) {
        if (source == null) writableDatabase.delete("seen", null, null) else writableDatabase.delete("seen", "source=?", arrayOf(source))
    }

    @Synchronized fun cameras(): Map<Long, Boolean> = readableDatabase.rawQuery("SELECT id, has FROM camera", null).use { c ->
        HashMap<Long, Boolean>().apply { while (c.moveToNext()) put(c.getLong(0), c.getInt(1) == 1) }
    }

    @Synchronized fun setCamera(id: Long, has: Boolean) {
        writableDatabase.insertWithOnConflict("camera", null, ContentValues().apply { put("id", id); put("has", if (has) 1 else 0) }, SQLiteDatabase.CONFLICT_REPLACE)
    }
}

/** 周期任务（照 service/KeepAliveWorker）：每 15 分钟、连着不计费网络且电量不低时醒来读一轮；手机被系统冻结时 Core 的命令发不下来，靠它自己醒。
 *  连不上 Core 就直接返回；一轮在 App 的协程里跑，这里只等它跑完 */
class ImageReadWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result {
        if (CrashGuard.safeMode) return Result.success()
        val g = App.graph
        // 刚被系统叫醒时长连接可能还在重连：前台服务在就等它一会儿，还连不上就算了
        if (g.client.state.value !is ConnState.Connected) {
            if (!CoreService.running) return Result.success()
            withTimeoutOrNull(20_000) { g.client.state.first { it is ConnState.Connected } } ?: return Result.success()
        }
        ImageReader.kick(applicationContext)?.join()
        return Result.success()
    }

    companion object {
        private val idle = Constraints.Builder().setRequiredNetworkType(NetworkType.UNMETERED).setRequiresBatteryNotLow(true).build()

        fun schedule(ctx: Context) {
            WorkManager.getInstance(ctx).enqueueUniquePeriodicWork(
                "pam-image-read", ExistingPeriodicWorkPolicy.KEEP,
                PeriodicWorkRequestBuilder<ImageReadWorker>(15, TimeUnit.MINUTES).setConstraints(idle).build(),
            )
        }

        /** 这一轮读完还有剩：过了两轮的最小间隔再来一轮。REPLACE：正在跑的那次（就是它叫的这一轮）被换掉也没关系，一轮在 App 的协程里、此时已经跑完 */
        fun enqueueNext(ctx: Context) {
            WorkManager.getInstance(ctx).enqueueUniqueWork(
                "pam-image-read-next", ExistingWorkPolicy.REPLACE,
                OneTimeWorkRequestBuilder<ImageReadWorker>().setInitialDelay(ImageRules.GAP_MS + 5_000, TimeUnit.MILLISECONDS).setConstraints(idle).build(),
            )
        }
    }
}

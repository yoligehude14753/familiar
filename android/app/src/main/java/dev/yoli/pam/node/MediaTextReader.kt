// 录音和视频转成文字（docs/design/media-text.md）的手机这一头：和读图同样的时机（Wi-Fi，且充电或熄屏），每轮挑几条新出现的录音、视频
// （没有新的再按 Core 给的 backfill 补存量），把开头 max_seconds 秒的声音解成 16 kHz 单声道 PCM，视频再取几帧在本机识字，
// POST /v1/ingest/media 交给 Core；Core 闲时转写、写成观察。读图那一轮跑完接着跑一轮（ImageReader.kick），同一个周期任务。
// 设置 › 数据源点「立即同步」（Core 事件 ingest.sync_requested，见 SyncKick）：kick(ctx) 绕过 10 分钟间隔马上跑一轮，60 s 内重复请求只跑一轮。
// 两个源 android.recordings / android.videos 的读取开关和「录音和视频转成文字」开关都在 Core（sources.list），本机不另存；
// 视频另随手机权限页的「相册」开关。送过的记在 ImageSeen（MediaStore 的 id 在图片、视频、音频之间不重复）。
package dev.yoli.pam.node

import android.content.Context
import android.media.MediaCodec
import android.media.MediaExtractor
import android.media.MediaFormat
import android.media.MediaMetadataRetriever
import android.os.Build
import android.os.SystemClock
import android.provider.MediaStore
import dev.yoli.pam.App
import dev.yoli.pam.Graph
import dev.yoli.pam.diag.AppLog
import dev.yoli.pam.diag.CrashGuard
import dev.yoli.pam.net.AuthApi
import dev.yoli.pam.net.BackgroundPause
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.service.WakeHold
import dev.yoli.pam.ui.ModuleStore
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.nio.ByteOrder

object MediaTextReader {
    private const val TAG = "MediaText"
    private const val PREFS = "pam_node_media_text"
    private const val SENT = 1

    @Volatile private var registered: String? = null
    /** 同一时刻只跑一轮：读图那条路已经有 ImageReader.running，「立即同步」会绕过它直接叫这里，自己再加一道 */
    private val running = Mutex()
    /** 上次「立即同步」跑的时刻（elapsedRealtime，只在这个进程里有意义） */
    @Volatile private var lastKickMs = 0L

    /** 读图那一轮之后调（已在 ImageReader 的锁里）。条件不满足、开关关着、离上一轮不到 10 分钟都直接返回；
     *  已经有一轮在跑就跳过，不排队——那一轮本来就在读同样这两个源 */
    suspend fun round(g: Graph, force: Boolean, fresh: Boolean) {
        if (!running.tryLock()) return
        try { roundLocked(g, force, fresh) } finally { running.unlock() }
    }

    /** 设置 › 数据源点了「立即同步」（Core 事件 ingest.sync_requested，source = android.recordings / android.videos）：
     *  马上跑一轮，不等 10 分钟间隔、也不等 15 分钟的周期任务。Wi-Fi、充电 / 熄屏、电量、Core 的读取开关这些条件照旧（和读图那一路一致）。
     *  60 s 内的重复请求只跑一轮（SyncKick.due）；有一轮在跑就跳过；出什么错都只进日志，不往 UI 抛 */
    fun kick(ctx: Context) {
        if (CrashGuard.safeMode) return
        val g = runCatching { App.graph }.getOrNull() ?: return
        val now = SystemClock.elapsedRealtime()
        synchronized(this) {
            if (!SyncKick.due(now, lastKickMs)) { AppLog.i(TAG, "60 s 内重复的「立即同步」：跳过这一轮"); return }
            lastKickMs = now
        }
        g.scope.launch {
            try { round(g, force = true, fresh = false) }
            catch (e: CancellationException) { throw e }
            catch (e: Throwable) { AppLog.w(TAG, "立即同步这一轮出错", e) }
        }
    }

    private suspend fun roundLocked(g: Graph, force: Boolean, fresh: Boolean) {
        val ctx: Context = g.app
        if (fresh) registered = null
        if (g.client.state.value !is ConnState.Connected || BackgroundPause.paused) return
        if (!DataSources.moduleOn() || ModuleStore.state.value.isOff("ingest")) return
        val session = g.store.session() ?: return
        val sp = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val now = System.currentTimeMillis()
        val next = sp.getLong("next", 0L)
        if (!force && now < next && next - now <= ImageRules.GAP_MS) return
        val audioOk = canAudio(ctx)
        val videoOk = MediaRows.reach(ctx).videos != MediaRows.Reach.NONE && DataSources.enabled(ctx, DataSources.Source.Photos)
        if (ImageRules.waitFor(audioOk || videoOk, ImageReader.sys(ctx)) != null) return
        sp.edit().putLong("next", now + ImageRules.GAP_MS).apply()

        val perm = "${if (audioOk) "granted" else "denied"}/${if (videoOk) "granted" else "denied"}"
        if (registered != perm) {
            rpc(g, "sources.register", jsonOf("source" to MediaTextRules.RECORDINGS, "platform" to "android", "origin_kind" to "device", "permission" to if (audioOk) "granted" else "denied", "control_only" to true))
            rpc(g, "sources.register", jsonOf("source" to MediaTextRules.VIDEOS, "platform" to "android", "origin_kind" to "device", "permission" to if (videoOk) "granted" else "denied", "control_only" to true))
            registered = perm
        }
        // 控制视图只要开关 / 水位和轻量 media_text（on / max_seconds / frames / backfill），旧 Core 忽略 control_only 仍回完整形状
        val list = rpc(g, "sources.list", jsonOf("control_only" to true))
        val set = list.obj("media_text") ?: return // 旧 Core 没有这项：不送
        if (set.bool("on") != true) return
        val listed = list.objs("sources").associateBy { it.str("source") }
        val readOn = MediaTextRules.SOURCES.filter { ImageRules.readOn(listed[it], g.nodeId) }
            .filter { if (it == MediaTextRules.RECORDINGS) audioOk else videoOk }
        if (readOn.isEmpty()) return
        val maxSeconds = MediaTextRules.secondsOf(runCatching { set["max_seconds"]!!.jsonPrimitive.int }.getOrNull())
        val frames = runCatching { set["frames"]!!.jsonPrimitive.int }.getOrDefault(3).coerceIn(0, 10)
        val backfill = set.bool("backfill") != false

        val base = MediaTextRules.SOURCES.associateWith { s -> sp.getLong("base.$s", 0L).takeIf { it > 0 } ?: now.also { sp.edit().putLong("base.$s", it).apply() } }
        val all = (if (audioOk) recordings(ctx) else emptyList()) + (if (videoOk) videos(ctx) else emptyList())
        val seen = ImageReader.seen(ctx)
        val store = PartsStore(ctx)
        val done = seen.states().keys
        // 原件变了（字节数 / 修改时间 / 时长不再是本地记的那个）：当没送过，按新 origin 重送，旧段不混进新原件
        val changed = all.filter { m -> m.id in done && store.ver(MediaTextParts.key(m.source, m.id))?.let { it != verOf(m) } == true }
        val queue = MediaTextRules.pick(all, done - changed.map { it.id }.toSet(), readOn, base, backfill)
        if (queue.isEmpty()) return
        val bases = AuthApi.bulkBases(session.coreUrl).map { it.url } // /v1/ingest/media 的小请求（大小不到阈值）：原来的路
        var sent = 0 // 整条送完（各段都 200 / 409）的条数
        var parts = 0 // 这一轮送出的段数
        var budget = MediaTextParts.PARTS_PER_ROUND // 一轮的段数上限：长录音不把这一轮（和 Core）占满
        var more = false // 这一轮还有没送完的（段数用完、网络断、某条失败的段）：过了最小间隔再来一轮
        var ocr: ImageOcr? = null
        WakeHold.during(ctx) { try { // 熄屏后 CPU 不打盹：解码、识字、上传中途不被挂起
            row@ for ((m, isNew) in queue) {
                if (budget <= 0) { more = true; break }
                if (g.client.state.value !is ConnState.Connected || BackgroundPause.paused || ImageRules.waitFor(true, ImageReader.sys(ctx)) != null) { more = true; break }
                val video = m.source == MediaTextRules.VIDEOS
                val key = MediaTextParts.key(m.source, m.id)
                val ver = verOf(m)
                // 原件指纹：廉价指纹 + （算得起才上的）整份 sha256；同一原件各段共用这一个 origin
                val sha = if (!video && MediaTextParts.shaAffordable(m.bytes)) runCatching { sha256(ctx, m) }.getOrNull() else null
                val contentVer = MediaTextParts.contentVer(ver, sha)
                val origin = MediaTextParts.originId(key, contentVer)
                val plan = planOf(m, video, maxSeconds)
                val did = if (store.origin(key) == origin) store.done(origin) else emptySet() // 断点：这个原件已经送成的段
                val framesText = if (video && frames > 0) runCatching { frameText(ctx, m, frames, ocr ?: ImageOcr(ctx).also { ocr = it }) }.getOrNull() else null
                var whole = true // 这条的所有段都送成了
                for (p in plan) {
                    if (p.no in did) continue
                    if (budget <= 0) { whole = false; more = true; break }
                    if (g.client.state.value !is ConnState.Connected || BackgroundPause.paused) { whole = false; more = true; break }
                    // 最后一段收到原件末尾：多给 1 ms，别把正好落在末尾的那一帧解码数据丢掉
                    val endMs = if (p.no == p.total) p.endMs + 1 else p.endMs
                    val pcm = try { decode(ctx, m, p.startMs, endMs, p.bytes) } catch (e: CancellationException) { throw e } catch (e: Throwable) { AppLog.w(TAG, "解不出第 ${p.no}/${p.total} 段", e); null }
                    val name = MediaTextParts.name(origin, p)
                    // 本地先校一道（Core 的 ^[A-Za-z0-9_-]{1,80}$）：不合规就是 400，白往返一次还留不下断点
                    if (!MediaTextParts.nameOk(name)) { AppLog.w(TAG, "段名 $name 不合规，${m.name} 这条先不送"); whole = false; break }
                    val meta = jsonOf("kind" to if (video) "video" else "audio", "name" to m.name, "observed_at" to m.at, "duration_ms" to m.durationMs,
                        "fresh" to isNew, "frames_text" to framesText,
                        // 文件原始信息（毫秒）：进相册 / 文件夹的时间、最后修改时间、格式、字节数。旧 Core 忽略这几个键
                        "added_at" to m.added.takeIf { it > 0 }, "modified_at" to m.modified.takeIf { it > 0 }, "mime" to m.mime, "size" to m.bytes.takeIf { it > 0 },
                        // 原件（id + 指纹 + 时长）与这一段的区间：Core 侧按 origin 聚合回来。旧 Core 忽略这两个键
                        "origin" to jsonOf("id" to origin, "content_ver" to contentVer, "dur_ms" to m.durationMs),
                        "part" to jsonOf("no" to p.no, "total" to p.total, "start_ms" to p.startMs, "end_ms" to p.endMs)).toString()
                    val (code, errCode) = send(g, bases, session.accessToken, m, name, meta, pcm)
                    when (MediaTextParts.verdict(code, errCode)) {
                        // 只有 200（送进去了）和「409 已存在」算送成：记断点，已成的段下一轮不重投
                        MediaTextParts.Verdict.Done, MediaTextParts.Verdict.Exists -> {
                            store.put(key, ver, origin); store.mark(origin, p.no); budget--; parts++
                        }
                        // 读取 / 开关在 Core 那边关了，或者身份、入口不对：整轮停，不 mark，下一轮重读开关
                        MediaTextParts.Verdict.Stop -> { whole = false; break@row }
                        // 400 / 413 / 415：不 mark，这一条当轮放弃（断点保留），下一轮再来，原因进日志
                        MediaTextParts.Verdict.Reject, MediaTextParts.Verdict.Retry -> {
                            AppLog.w(TAG, "第 ${p.no}/${p.total} 段没送成（HTTP $code ${errCode ?: ""}），留着下一轮")
                            whole = false
                            store.put(key, ver, origin)
                            break
                        }
                    }
                    delay(MediaTextParts.PART_GAP_MS) // 段间留缝（400 ms）：不连打 Core
                }
                if (whole) { seen.mark(m.source, listOf(m.id to SENT)); store.clear(origin); sent++ }
                else more = true
            }
        } finally { ocr?.close() } }
        AppLog.i(TAG, "这一轮送了 $sent 条 / $parts 段")
        if (more || (sent > 0 && sent == queue.size)) runCatching { ImageReadWorker.enqueueNext(ctx) }
    }

    /** 这条录音 / 视频的廉价指纹（不进文件，只看 MediaStore 给的字节数、修改时间、时长） */
    private fun verOf(m: MediaTextRules.Media): String = MediaTextParts.cheapVer(m.bytes, m.modified, m.durationMs)

    /** 段计划：视频仍只送开头 maxSeconds 一段（取帧也只看开头）；录音按 ≤min(max_seconds, 300 s) 切，时长不知道就按同一宽度一段。
     *  段宽要跟着 Core 的 max_seconds 收：Core 的 cap 是 max_seconds×32,000+32,000（entry/ingest_http.py），
     *  只按固定 300 s 切的话，Core 把 max_seconds 配小（比如 120 s）时每段都会 413，而 413 不 mark，这条录音就永远送不上去 */
    private fun planOf(m: MediaTextRules.Media, video: Boolean, maxSeconds: Int): List<MediaTextParts.Part> {
        val window = maxSeconds * 1000L
        if (video) return listOf(MediaTextParts.Part(1, 1, 0, (if (m.durationMs > 0) minOf(m.durationMs, window) else window).coerceAtLeast(1)))
        val w = minOf(window, MediaTextParts.PART_MS)
        return MediaTextParts.plan(m.durationMs, w).ifEmpty { listOf(MediaTextParts.Part(1, 1, 0, w.coerceAtLeast(1))) }
    }

    /** 整份文件的 sha256（只在小文件上调：MediaTextParts.shaAffordable） */
    private fun sha256(ctx: Context, m: MediaTextRules.Media): String? =
        ctx.contentResolver.openInputStream(uri(m))?.use { ins ->
            val md = java.security.MessageDigest.getInstance("SHA-256")
            val buf = ByteArray(64 * 1024)
            while (true) {
                val n = ins.read(buf)
                if (n < 0) break
                md.update(buf, 0, n)
            }
            md.digest().joinToString("") { "%02x".format(it) }
        }

    /** 断点：每个原件送到哪一段（prefs：ver.<key> / origin.<key> / done.<origin> = "1,2,3"）；原件变了 origin 就变，从头来 */
    private class PartsStore(ctx: Context, prefs: String = PREFS) {
        private val sp = ctx.getSharedPreferences(prefs, Context.MODE_PRIVATE)
        fun ver(key: String): String? = sp.getString("ver.$key", null)
        fun origin(key: String): String? = sp.getString("origin.$key", null)
        fun done(origin: String): Set<Int> = sp.getString("done.$origin", null)?.split(',')?.mapNotNull { it.toIntOrNull() }?.toSet() ?: emptySet()
        fun put(key: String, ver: String, origin: String) = sp.edit().putString("ver.$key", ver).putString("origin.$key", origin).apply()
        fun mark(origin: String, no: Int) = sp.edit().putString("done.$origin", (done(origin) + no).sorted().joinToString(",")).apply()
        fun clear(origin: String) = sp.edit().remove("done.$origin").apply()
    }

    private suspend fun rpc(g: Graph, method: String, params: JsonObject): JsonObject =
        g.client.request(method, params, timeoutMs = 15_000, waitConnectedMs = 0)

    /** 送一段：网络错、5xx（Verdict.Retry）同轮再试 ATTEMPTS 次；其余原样回。回 (HTTP 状态码, 错误体里的 code)，网络全不通是 (0, null) */
    private suspend fun send(g: Graph, bases: List<String>, token: String, m: MediaTextRules.Media, name: String, meta: String, pcm: ByteArray?): Pair<Int, String?> {
        var last: Pair<Int, String?> = 0 to null
        for (i in 0 until MediaTextParts.ATTEMPTS) {
            last = upload(g, bases, token, m.source, name, meta, pcm)
            if (MediaTextParts.verdict(last.first, last.second) != MediaTextParts.Verdict.Retry) return last
            if (i < MediaTextParts.ATTEMPTS - 1) delay(1_500L shl i)
        }
        return last
    }

    /** 投一段给 Core：source / name 由调用方给（节律那条路是 android.recordings / android.videos + MediaStore id 的段名，
     *  按需取回（MediaCommands）是 android.recordings + <origin>-p<k>of<n>）。回 (HTTP 状态码, 错误体里的 code)：
     *  409 靠 code 分「读取关着」和「已存在」，413 / 415 是段太大或格式不对，404 是源没登记（registered 清掉下轮重登记）。 */
    internal fun upload(g: Graph, bases: List<String>, token: String, source: String, name: String, meta: String, pcm: ByteArray?): Pair<Int, String?> {
        val body = MultipartBody.Builder().setType(MultipartBody.FORM)
            .addFormDataPart("meta", null, meta.toRequestBody("application/json".toMediaType()))
            .apply { if (pcm != null && pcm.isNotEmpty()) addFormDataPart("audio", "audio.pcm", pcm.toRequestBody("application/octet-stream".toMediaType())) }
            .build()
        for (base in bases) {
            val req = Request.Builder().url("$base/v1/ingest/media?source=$source&name=$name&device_id=${g.nodeId}")
                .header("Authorization", "Bearer $token").post(body).build()
            val r = try { ImageReader.client(g).newCall(req).execute() } catch (e: IOException) { AppLog.w(TAG, "送录音 / 视频没通", e); continue }
            r.use { res ->
                if (res.code == 404) registered = null
                if (res.code != 200 && res.code != 409) AppLog.w(TAG, "送 $source / $name HTTP ${res.code}")
                // 409 有两种意思（读取关了 / 已存在），靠错误体里的 code 分开：最多读 4 KB
                val err = if (res.code == 200) null else runCatching { MediaTextParts.errCodeOf(res.peekBody(4_096L).string()) }.getOrNull()
                return res.code to err
            }
        }
        return 0 to null
    }

    // ---------------- 解码 ----------------

    /** 按需取回（MediaCommands.media.fetch）用：从 startMs 起 maxSeconds 秒的声音。
     *  与节律那条路同一个实现（seek 到同步点、按 PTS 过滤、不在内存里攒整段），只多一层「秒 → 这一段的字节上限」的换算。 */
    internal fun decodePart(ctx: Context, m: MediaTextRules.Media, startMs: Long, maxSeconds: Int): ByteArray? =
        decode(ctx, m, startMs, startMs + maxSeconds * 1_000L, MediaTextParts.msToBytes(maxSeconds * 1_000L))

    /** 原件 [startMs, endMs) 这一段的声音 → 16 kHz 单声道 16 位小端（最多 cap 字节）；没有音轨返回 null。
     *  先 seek 到 startMs 前的同步点，再把 startMs 之前的样本只丢不解；解出一块换一块，不在内存里攒原始采样率的整段 */
    private fun decode(ctx: Context, m: MediaTextRules.Media, startMs: Long, endMs: Long, cap: Int): ByteArray? {
        val ex = MediaExtractor()
        try {
            ctx.contentResolver.openFileDescriptor(uri(m), "r")?.use { ex.setDataSource(it.fileDescriptor) } ?: return null
            val track = (0 until ex.trackCount).firstOrNull { ex.getTrackFormat(it).getString(MediaFormat.KEY_MIME)?.startsWith("audio/") == true } ?: return null
            ex.selectTrack(track)
            val fmt = ex.getTrackFormat(track)
            val codec = MediaCodec.createDecoderByType(fmt.getString(MediaFormat.KEY_MIME)!!)
            var channels = fmt.getInteger(MediaFormat.KEY_CHANNEL_COUNT)
            var rate = fmt.getInteger(MediaFormat.KEY_SAMPLE_RATE)
            val startUs = startMs * 1000
            val limitUs = endMs * 1000
            // 跳到这一段开头的同步点：压缩音频可能只能退到更早（甚至 0），早于 startUs 的解出来直接丢（下面的 PTS 判断）
            if (startUs > 0) ex.seekTo(startUs, MediaExtractor.SEEK_TO_CLOSEST_SYNC)
            val out = ByteArrayOutputStream()
            try {
                codec.configure(fmt, null, null, 0)
                codec.start()
                val info = MediaCodec.BufferInfo()
                var inDone = false
                var idle = 0
                while (idle < 300) { // 送完输入后 3 秒还没等到结束标记：当它结束了
                    if (!inDone) {
                        val i = codec.dequeueInputBuffer(10_000)
                        if (i >= 0) {
                            val n = ex.readSampleData(codec.getInputBuffer(i)!!, 0)
                            val t = ex.sampleTime
                            if (n < 0 || t >= limitUs) { codec.queueInputBuffer(i, 0, 0, 0, MediaCodec.BUFFER_FLAG_END_OF_STREAM); inDone = true }
                            else { codec.queueInputBuffer(i, 0, n, t, 0); ex.advance() }
                        }
                    }
                    val o = codec.dequeueOutputBuffer(info, 10_000)
                    if (o == MediaCodec.INFO_TRY_AGAIN_LATER && inDone) idle++
                    if (o == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                        codec.outputFormat.let { channels = it.getInteger(MediaFormat.KEY_CHANNEL_COUNT); rate = it.getInteger(MediaFormat.KEY_SAMPLE_RATE) }
                    } else if (o >= 0) {
                        val buf = codec.getOutputBuffer(o)!!
                        if (info.size > 0 && info.presentationTimeUs >= startUs && info.presentationTimeUs <= limitUs) {
                            buf.position(info.offset); buf.limit(info.offset + info.size)
                            val shorts = ShortArray(info.size / 2)
                            buf.order(ByteOrder.LITTLE_ENDIAN).asShortBuffer().get(shorts)
                            out.write(MediaTextRules.toMono16k(shorts, channels, rate))
                        }
                        codec.releaseOutputBuffer(o, false)
                        if (info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0) break
                    }
                }
            } finally { runCatching { codec.stop() }; codec.release() }
            return out.toByteArray().let { it.copyOf(minOf(it.size, cap)) }
        } finally { ex.release() }
    }

    /** 视频几帧画面上的字：在本机识字，命中敏感规则（验证码、付款码、证件……）的那一帧不带出设备 */
    private suspend fun frameText(ctx: Context, m: MediaTextRules.Media, frames: Int, ocr: ImageOcr): String {
        val r = MediaMetadataRetriever()
        try {
            ctx.contentResolver.openFileDescriptor(uri(m), "r")?.use { r.setDataSource(it.fileDescriptor) } ?: return ""
            val texts = mutableListOf<String>()
            for (t in MediaTextRules.frameTimes(m.durationMs, frames)) {
                val bmp = (if (Build.VERSION.SDK_INT >= 27) r.getScaledFrameAtTime(t, MediaMetadataRetriever.OPTION_CLOSEST_SYNC, 1568, 1568)
                    else r.getFrameAtTime(t, MediaMetadataRetriever.OPTION_CLOSEST_SYNC)) ?: continue
                try { ocr.read(bmp, 0).takeIf { ImageSensitive.hit(it) == null }?.let { texts += it } } finally { bmp.recycle() }
            }
            return MediaTextRules.joinFrames(texts)
        } finally { runCatching { r.release() } }
    }

    // ---------------- 读系统 ----------------

    internal fun uri(m: MediaTextRules.Media) = if (m.source == MediaTextRules.VIDEOS) MediaRows.uri(m.id, true)
        else android.content.ContentUris.withAppendedId(MediaStore.Audio.Media.EXTERNAL_CONTENT_URI, m.id)

    internal fun canAudio(ctx: Context): Boolean = androidx.core.content.ContextCompat.checkSelfPermission(ctx,
        if (Build.VERSION.SDK_INT >= 33) android.Manifest.permission.READ_MEDIA_AUDIO else android.Manifest.permission.READ_EXTERNAL_STORAGE) ==
        android.content.pm.PackageManager.PERMISSION_GRANTED

    /** 录音清单。scope = SYNC 是节律那条路（只认录音）；ON_DEMAND 是 media.list / media.fetch 共用的那一套（连音乐也能点名取回）。
     *  判定全在 MediaTextRules.isRecording（目录 / 文件名 / IS_RECORDING / mime / is_music 的优先级），这里只负责把列读出来。
     *  MIUI/API 30 的 audio provider 不认 `data` 列（直接抛 Invalid column data），目录只能问 RELATIVE_PATH（API 29+）；
     *  更老的系统拿不到目录，退回 is_music=0 那一档。列按名字取，不靠位置 —— 有列被 provider 吞掉时不会读错值。 */
    internal fun recordings(ctx: Context, scope: MediaTextRules.Scope = MediaTextRules.Scope.SYNC): List<MediaTextRules.Media> {
        val rec = Build.VERSION.SDK_INT >= 31 // IS_RECORDING 只有 31+ 有（K20 是 API 30：没有这一列）
        val rel = Build.VERSION.SDK_INT >= 29 // RELATIVE_PATH 29+ 有
        val cols = listOfNotNull(MediaStore.Audio.Media._ID, MediaStore.Audio.Media.DISPLAY_NAME, MediaStore.Audio.Media.DATE_ADDED, MediaStore.Audio.Media.DURATION,
            MediaStore.Audio.Media.IS_RINGTONE, MediaStore.Audio.Media.IS_ALARM, MediaStore.Audio.Media.IS_NOTIFICATION, MediaStore.Audio.Media.IS_MUSIC,
            if (rec) MediaStore.Audio.Media.IS_RECORDING else null,
            if (rel) MediaStore.Audio.Media.RELATIVE_PATH else null,
            MediaStore.Audio.Media.DATE_MODIFIED, MediaStore.Audio.Media.MIME_TYPE, MediaStore.Audio.Media.SIZE, MediaStore.Audio.Media.DATE_TAKEN).toTypedArray()
        val out = ArrayList<MediaTextRules.Media>()
        runCatching {
            ctx.contentResolver.query(MediaStore.Audio.Media.EXTERNAL_CONTENT_URI, cols, null, null, null)?.use { c ->
                fun i(n: String) = c.getColumnIndex(n)
                fun flag(n: String): Boolean = i(n).let { it >= 0 && !c.isNull(it) && c.getInt(it) == 1 }
                fun num(n: String): Long = i(n).let { if (it >= 0 && !c.isNull(it)) c.getLong(it) else 0L }
                fun txt(n: String): String? = i(n).let { if (it >= 0 && !c.isNull(it)) c.getString(it) else null }
                while (c.moveToNext()) {
                    val isRec = rec && flag(MediaStore.Audio.Media.IS_RECORDING)
                    val ringtone = flag(MediaStore.Audio.Media.IS_RINGTONE)
                    val alarm = flag(MediaStore.Audio.Media.IS_ALARM)
                    val notification = flag(MediaStore.Audio.Media.IS_NOTIFICATION)
                    val music = flag(MediaStore.Audio.Media.IS_MUSIC)
                    val name = txt(MediaStore.Audio.Media.DISPLAY_NAME).orEmpty()
                    val mime = txt(MediaStore.Audio.Media.MIME_TYPE)
                    val path = if (rel) txt(MediaStore.Audio.Media.RELATIVE_PATH) else null
                    val isRecording = MediaTextRules.isRecording(name, path, mime, ringtone, alarm, notification, music, isRec)
                    if (!MediaTextRules.listed(scope, isRecording, ringtone, alarm, notification)) continue
                    val added = num(MediaStore.Audio.Media.DATE_ADDED) * 1000
                    val taken = num(MediaStore.Audio.Media.DATE_TAKEN)
                    out += MediaTextRules.Media(num(MediaStore.Audio.Media._ID), MediaTextRules.RECORDINGS, name, if (taken > 0) taken else added, added,
                        num(MediaStore.Audio.Media.DURATION), modified = num(MediaStore.Audio.Media.DATE_MODIFIED) * 1000, mime = mime,
                        bytes = num(MediaStore.Audio.Media.SIZE), recording = isRecording)
                }
            }
        }.onFailure { AppLog.w(TAG, "查录音出错", it) }
        // 留痕：这轮认了哪几条（真机核 D22 时先看这一行 —— MIUI 标成 is_music=1 的录音现在应该出现在这里）
        if (out.isNotEmpty()) AppLog.i(TAG, "录音清单(${scope.name}) ${out.size} 条：" + out.take(8).joinToString(" ") { "${it.id}:${it.name}" })
        return out
    }

    private fun videos(ctx: Context): List<MediaTextRules.Media> {
        val cols = arrayOf(MediaStore.Video.Media._ID, MediaStore.Video.Media.DISPLAY_NAME, MediaStore.Video.Media.DATE_ADDED, MediaStore.Video.Media.DURATION, MediaStore.Video.Media.DATE_TAKEN,
            MediaStore.Video.Media.DATE_MODIFIED, MediaStore.Video.Media.MIME_TYPE, MediaStore.Video.Media.SIZE)
        val out = ArrayList<MediaTextRules.Media>()
        runCatching {
            ctx.contentResolver.query(MediaStore.Video.Media.EXTERNAL_CONTENT_URI, cols, null, null, null)?.use { c ->
                while (c.moveToNext()) {
                    val added = c.getLong(2) * 1000
                    val taken = c.getLong(4)
                    out += MediaTextRules.Media(c.getLong(0), MediaTextRules.VIDEOS, c.getString(1) ?: "", if (taken > 0) taken else added, added, c.getLong(3),
                        modified = c.getLong(5) * 1000, mime = c.getString(6), bytes = c.getLong(7))
                }
            }
        }.onFailure { AppLog.w(TAG, "查视频出错", it) }
        return out
    }
}

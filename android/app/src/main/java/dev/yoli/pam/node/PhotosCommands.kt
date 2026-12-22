// 照片命令（照 Muse photos.*，muse-android 逆向 §1.3）：photos.search 查 MediaStore 的图片和视频（MediaRows，可按 ML Kit 端上标签过滤图片），photos.upload 把原文件传到 Core /v1/files，
// photos.upload_status 查上传进度拿 file_id（一律走 /v1/uploads 续传会话，达到阈值且有 https 入口 / 局域网时直连）；photos.save 把 Core 的产物（剪好的成片）下载进相册 / 下载目录，
// photos.save_status 查进度（MediaRows.saveDir）。用法：NodeExecutor.modules 里已列 PhotosCommands()；三档组 Photos（读，默认允许），permission tag photos。
// 上传在后台协程逐张进行，每传完一张存盘（UploadLedger）：App 被杀后 photos.upload_status 查得到进度、没传完的接着传；photos.upload_cancel 停掉没传的（T-174）。
// 鉴权和地址照 net/Uploads.kt：session 的 accessToken + AuthApi.bulkBases(coreUrl)。
package dev.yoli.pam.node

import android.Manifest
import android.content.ContentResolver
import android.content.ContentUris
import android.content.Context
import android.media.ExifInterface
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.MediaStore
import android.util.Size
import com.google.mlkit.vision.common.InputImage
import com.google.mlkit.vision.label.ImageLabeling
import com.google.mlkit.vision.label.defaults.ImageLabelerOptions
import dev.yoli.pam.App
import dev.yoli.pam.R
import dev.yoli.pam.net.AuthApi
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import java.util.concurrent.ConcurrentHashMap
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException

class PhotosCommands : CommandModule {
    private val searchDesc = """
        在用户手机相册里查找照片和视频。不填参数时按拍摄时间倒序列出最近的照片和视频。
        参数：media 只看 image（照片）/ video（视频）/ all（默认，两者都要）；limit 返回条数，默认 50、最多 200；offset 跳过多少条，用上一次结果里的 next_offset 翻页；
        start_date / end_date 拍摄时间范围（ISO 8601，如 2026-10-01 或 2026-10-01T08:00:00+08:00，只给日期时 end_date 含当天）；
        album 相册名（等于系统相册 / 文件夹名，如 Camera、Screenshots、WeiXin）；
        source 来源：camera（相机拍的）、screenshots（截图）、downloads（下载的）、other（其余，如聊天软件保存的）；
        favorites_only=true 只看收藏（Android 11 及以上才支持）；mime_type 如 image/jpeg、png、image/*、video/mp4、video/*；
        labels 图片内容标签（数组或逗号分隔），由手机端上模型识别，标签词表是英文（如 Dog、Cat、Food、Beach、Sky、Flower、Car、Selfie、Plant、Building），必须用英文填，任一命中即保留；带 labels 时只查照片。
        结果：photos 每项有 photo_id（后续 photos.upload 用）、media（image / video）、name、mime、width、height、size（字节）、taken_at（手机本地时区时间，报给用户时按这个本地时间说）、album、source、favorite、
        duration_sec（视频时长，秒）、location（{latitude, longitude}，只有手机授予了「照片位置」权限且照片或视频带 GPS 时才有）；count 本次条数；truncated=true 表示还有更多，用 next_offset 继续。
        带 labels 时：每张图要在手机上识别，单次最多扫描 300 张候选，结果给出 scanned（扫描了几张）、scan_exhausted（候选是否已扫完）；
        此时 offset / next_offset 是「候选」的偏移，没扫完要继续找就用 next_offset 再调一次。要看照片内容先用 photos.upload 上传，不要凭标签猜细节。
        图片和视频是两项系统权限：要的那类没授权时返回 permission_denied（message 以 permission_missing: video / image 开头），只缺一类时结果里带 permission_missing 与 access_note——
        这两种情况都是「读不到」，不是「没有」，不要对用户说相册里没有，照 message 告诉用户去哪里开。
    """.trimIndent()

    private val uploadDesc = """
        把用户手机里的照片或视频原文件上传到 Familiar，之后才能看到内容或发给别处。参数 photo_ids：photos.search 结果里的 photo_id 数组（也可传 JSON 数组字符串或逗号分隔），一次最多 50 个。
        命令立即返回 upload_id、total（实际要传的张数）和 missing（手机里已找不到的 id）；上传在手机后台逐张进行，
        之后用 photos.upload_status 传 upload_id 查进度，status 为 done / partial 时从 files 里取每张的 file_id。不要因为还没传完就重复调用本命令，重复调用会重复上传。
    """.trimIndent()

    private val statusDesc = """
        查询 photos.upload 的上传进度。参数 upload_id：photos.upload 返回的 upload_id。
        结果：status（running 进行中 / done 全部成功 / partial 部分失败 / failed 全部失败）、done 已处理张数、total 总张数、
        files 已成功的 [{photo_id, file_id, name, url}]、errors 失败的 [{photo_id, error}]、stopped 被停下、没传的不再传。running 时稍等几秒再查；
        上传记录存在手机上，App 被系统杀掉或重启后照样查得到，没传完的会从下一张接着传（结果带 resumed 和 note）。
    """.trimIndent()

    private val cancelDesc = """
        停掉 photos.upload 还没传完的上传：正在传的这一张传完就停，没传的不再传。参数 upload_id。结果同 photos.upload_status（status=stopped，files 是已经传完的）。
        用户说不传了、或这件事不做了时用；之后要传剩下的就重新 photos.upload 那几张。
    """.trimIndent()

    private val saveDesc = """
        把 Familiar 做好的文件（剪好的视频、做好的图）存进用户手机：视频进相册 Movies/Familiar，图片进 Pictures/Familiar，其余进「下载」Download/Familiar。
        参数 url：Core 给的产物地址（/v1/artifacts/<id>/file）；name 文件名；mime、size 可选。命令立即返回 save_id，手机后台下载、写入，
        之后用 photos.save_status 查。只是放进用户自己的手机，不发布、不分享；存进去的不会再当「相册新增」上报。
    """.trimIndent()

    private val saveStatusDesc = """
        查询 photos.save 的进度。参数 save_id。结果：status（running / done / failed）、percent 下载进度；done 时带 name（手机上的文件名）、
        relative_path（所在目录，如 Movies/Familiar/）、uri；failed 时 error 写原因。记录只在手机内存里，App 重启后查不到。
    """.trimIndent()

    override val specs = listOf(
        CommandSpec(
            "photos.search", searchDesc,
            optional = mapOf(
                "media" to str("image / video / all，默认 all"),
                "limit" to int("返回条数，默认 50，最多 200"),
                "offset" to int("翻页偏移，用上次结果的 next_offset"),
                "start_date" to str("拍摄时间起点，ISO 8601"),
                "end_date" to str("拍摄时间终点，ISO 8601；只给日期时含当天"),
                "album" to str("相册 / 文件夹名，如 Camera、Screenshots"),
                "source" to str("camera / screenshots / downloads / other"),
                "favorites_only" to bool("只看收藏（Android 11+）"),
                "mime_type" to str("如 image/jpeg、png、image/*、video/*"),
                "labels" to arr("英文图像标签，如 [\"Dog\",\"Beach\"]，任一命中即保留"),
            ),
            permissions = listOf("photos"), hitl = NodePolicy.Group.Photos,
        ),
        CommandSpec(
            "photos.upload", uploadDesc,
            required = mapOf("photo_ids" to arr("photos.search 返回的 photo_id，最多 50 个")),
            permissions = listOf("photos"), hitl = NodePolicy.Group.Photos,
        ),
        CommandSpec(
            "photos.upload_status", statusDesc,
            required = mapOf("upload_id" to str("photos.upload 返回的 upload_id")),
        ),
        CommandSpec(
            "photos.upload_cancel", cancelDesc,
            required = mapOf("upload_id" to str("photos.upload 返回的 upload_id")),
        ),
        CommandSpec(
            "photos.save", saveDesc,
            required = mapOf("url" to str("Core 产物文件地址 /v1/artifacts/<id>/file"), "name" to str("存到手机上的文件名")),
            optional = mapOf("mime" to str("文件类型，如 video/mp4"), "size" to int("字节数，下完核对")),
            hitl = NodePolicy.Group.Photos,
        ),
        CommandSpec(
            "photos.save_status", saveStatusDesc,
            required = mapOf("save_id" to str("photos.save 返回的 save_id")),
        ),
    )

    override suspend fun run(command: String, p: JsonObject, x: NodeCtx): JsonObject = when (command) {
        "photos.search" -> search(p, x)
        "photos.upload" -> { needPhotos(x); upload(p, x) }
        "photos.upload_status" -> status(p, x)
        "photos.upload_cancel" -> cancel(p, x)
        "photos.save" -> save(p, x)
        "photos.save_status" -> saveStatus(p)
        else -> invalid("unknown command $command")
    }

    /** 照片或视频任一授权就通过（API 34+ 只选了部分也算），查不到的那类系统自己滤掉 */
    private suspend fun needPhotos(x: NodeCtx) {
        x.need(MediaRows.permissions(), tr(R.string.nd_photos_perm), "photos", anyOf = true)
    }

    // ---------------- photos.search ----------------

    private class Row(
        val id: Long, val name: String, val mime: String, val width: Int, val height: Int, val size: Long,
        val taken: Long, val album: String?, val path: String?, val video: Boolean, val durationMs: Long?, val favorite: Boolean?,
    )

    private suspend fun search(p: JsonObject, x: NodeCtx): JsonObject {
        val limit = (p.long("limit") ?: 50L).coerceIn(1, 200).toInt()
        val offset = (p.long("offset") ?: 0L).coerceAtLeast(0).toInt()
        val start = p.str("start_date")?.let { NodeExecutor.parseTime(it) ?: invalid("start_date 不是有效时间：$it") }
        val end = p.str("end_date")?.let { NodeExecutor.parseTime(it, endOfDay = true) ?: invalid("end_date 不是有效时间：$it") }
        if (start != null && end != null && start > end) invalid("start_date 晚于 end_date")
        val source = p.str("source")?.trim()?.lowercase()?.takeIf { it.isNotEmpty() }
        if (source != null && source !in SOURCES) invalid("source 只能是 camera / screenshots / downloads / other")
        val favOnly = p.bool("favorites_only") == true
        val labels = list(p, "labels").map { it.lowercase() }.distinct()
        val media = p.str("media")?.trim()?.lowercase()?.takeIf { it.isNotEmpty() }
        if (media != null && media !in MediaRows.MEDIA) invalid("media 只能是 image / video / all")
        val mime = p.str("mime_type")?.trim()?.lowercase()?.takeIf { it.isNotEmpty() }
        val kinds = when {
            labels.isNotEmpty() -> "image"
            media != null && media != "all" -> media
            mime != null && (mime.startsWith("video") || mime in VIDEO_EXT) -> "video"
            mime != null -> "image"
            else -> media
        }
        val firstGate = MediaRows.gate(MediaRows.reach(x.ctx), kinds)
        val asked = MediaReask.maybeAsk(x, firstGate.missing)
        val gate = if (firstGate.missing.isEmpty()) firstGate else MediaRows.gate(MediaRows.reach(x.ctx), kinds) // 前台弹框可能刚给了
        if (gate.blocked) fail("permission_denied", MediaRows.blockedMessage(gate, asked))

        val sel = mutableListOf(MediaRows.mediaClause(if (labels.isNotEmpty()) "image" else media))
        val args = mutableListOf<String>()
        // 拍摄时间优先 datetaken（毫秒），没有时退回 date_added（秒）
        start?.let { sel += "(${C_TAKEN} >= ? OR (${C_TAKEN} IS NULL AND ${C_ADDED} >= ?))"; args += it.toString(); args += (it / 1000).toString() }
        end?.let { sel += "(${C_TAKEN} < ? OR (${C_TAKEN} IS NULL AND ${C_ADDED} < ?))"; args += it.toString(); args += (it / 1000).toString() }
        p.str("album")?.trim()?.takeIf { it.isNotEmpty() }?.let { sel += "${C_BUCKET} LIKE ?"; args += it } // LIKE 不带通配符 = 忽略大小写的相等
        mime?.let { m ->
            val full = when {
                '/' in m -> m
                m in VIDEO_EXT -> "video/${if (m == "mov") "quicktime" else m}"
                else -> "image/$m"
            }
            if (full.endsWith("/*")) { sel += "${C_MIME} LIKE ?"; args += full.dropLast(1) + "%" }
            else { sel += "${C_MIME} = ?"; args += if (full == "image/jpg") "image/jpeg" else full }
        }
        source?.let { sel += sourceClause(it) }
        val favSupported = Build.VERSION.SDK_INT >= 30
        if (favOnly && favSupported) sel += "${MediaStore.MediaColumns.IS_FAVORITE} = 1"

        val cr = x.ctx.contentResolver
        val ctx = x.ctx
        val mediaLoc = x.granted(Manifest.permission.ACCESS_MEDIA_LOCATION)
        val where = sel.joinToString(" AND ")

        return withContext(Dispatchers.IO) {
            val out = mutableListOf<JsonObject>()
            val extra = MediaRows.partialNote(gate).toMutableList()
            if (labels.isEmpty()) {
                val rows = query(cr, where, args, limit + 1, offset)
                val more = rows.size > limit
                rows.take(limit).forEach { out += photoJson(ctx, it, mediaLoc, null) }
                extra += "truncated" to more
                extra += "next_offset" to (if (more) offset + limit else null)
                extra += "labels_vocabulary" to "可用 labels 按图片内容筛选，标签是英文（如 Dog、Food、Beach）。"
            } else {
                val rows = query(cr, where, args, LABEL_SCAN_MAX, offset)
                ensureMlKit(ctx)
                val labeler = ImageLabeling.getClient(ImageLabelerOptions.DEFAULT_OPTIONS)
                var scanned = 0
                var failed = 0
                try {
                    for (r in rows) {
                        if (out.size >= limit) break
                        scanned++
                        val found = runCatching { labelsOf(cr, labeler, r.id) }.getOrElse { failed++; null } ?: continue
                        val hit = found.filter { (t, _) -> labels.any { q -> t.equals(q, true) || t.lowercase().contains(q) } }
                        if (hit.isNotEmpty()) out += photoJson(ctx, r, mediaLoc, hit)
                    }
                } finally { labeler.close() }
                val exhausted = scanned == rows.size && rows.size < LABEL_SCAN_MAX
                extra += "scanned" to scanned
                extra += "scan_limit" to LABEL_SCAN_MAX
                extra += "scan_exhausted" to exhausted
                if (failed > 0) extra += "label_failed" to failed
                extra += "truncated" to !exhausted
                extra += "next_offset" to (if (!exhausted) offset + scanned else null)
                extra += "labels_vocabulary" to "标签来自 ML Kit 默认英文词表（约 400 个，如 Dog、Cat、Food、Beach、Sky、Flower、Car、Selfie、Plant、Building、Cake、Mountain），用英文填；置信度 ≥ 0.6 才算命中。"
            }
            jsonOf(
                "count" to out.size,
                "offset" to offset,
                "photos" to out,
                "timezone" to java.time.ZoneId.systemDefault().id,
                *extra.toTypedArray(),
                "location_note" to (if (mediaLoc) null else "手机未授予「照片位置」权限，结果不含拍摄地点。"),
                "favorites_note" to (if (favOnly && !favSupported) "这台手机系统低于 Android 11，不支持按收藏筛选，已忽略 favorites_only。" else null),
            ).let { o -> JsonObject(o.filterValues { it !is kotlinx.serialization.json.JsonNull }) }
        }
    }

    /** source 推断：相对路径 / 相册名里的 DCIM/Camera、Screenshots、Download */
    private fun sourceClause(s: String): String {
        // 列可能是 NULL：IFNULL 成空串，免得 NOT (NULL) 把整行排除
        val path = "IFNULL(${C_PATH}, '')"
        val bucket = "IFNULL(${C_BUCKET}, '')"
        val cam = "($path LIKE 'DCIM/Camera%' OR $bucket = 'Camera')"
        val shot = "($path LIKE '%Screenshots%' OR $bucket LIKE 'Screenshots')"
        val dl = "($path LIKE 'Download%')"
        return when (s) {
            "camera" -> "$cam AND NOT $shot"
            "screenshots" -> shot
            "downloads" -> "$dl AND NOT $shot"
            else -> "NOT $cam AND NOT $shot AND NOT $dl"
        }
    }

    private fun query(cr: ContentResolver, where: String, args: List<String>, limit: Int, offset: Int): List<Row> {
        val cols = buildList {
            addAll(listOf(MediaStore.MediaColumns._ID, MediaStore.MediaColumns.DISPLAY_NAME, C_MIME, MediaStore.MediaColumns.WIDTH,
                MediaStore.MediaColumns.HEIGHT, MediaStore.MediaColumns.SIZE, C_TAKEN, C_ADDED, C_BUCKET, C_PATH,
                MediaRows.C_TYPE, MediaStore.MediaColumns.DURATION))
            if (Build.VERSION.SDK_INT >= 30) add(MediaStore.MediaColumns.IS_FAVORITE)
        }.toTypedArray()
        val q = Bundle().apply {
            putString(ContentResolver.QUERY_ARG_SQL_SELECTION, where)
            if (args.isNotEmpty()) putStringArray(ContentResolver.QUERY_ARG_SQL_SELECTION_ARGS, args.toTypedArray())
            // Android 11+ 的 MediaStore 认 QUERY_ARG_LIMIT / OFFSET、不再接受排序串里的 LIMIT；Android 10 反过来
            if (Build.VERSION.SDK_INT >= 30) {
                putString(ContentResolver.QUERY_ARG_SQL_SORT_ORDER, "$C_TAKEN DESC, $C_ADDED DESC")
                putInt(ContentResolver.QUERY_ARG_LIMIT, limit)
                putInt(ContentResolver.QUERY_ARG_OFFSET, offset)
            } else putString(ContentResolver.QUERY_ARG_SQL_SORT_ORDER, "$C_TAKEN DESC, $C_ADDED DESC LIMIT $limit OFFSET $offset")
        }
        val out = mutableListOf<Row>()
        cr.query(MediaRows.FILES, cols, q, null)?.use { c ->
            while (c.moveToNext()) {
                val taken = if (c.isNull(6) || c.getLong(6) <= 0) c.getLong(7) * 1000 else c.getLong(6)
                val video = c.getInt(10) == MediaRows.TYPE_VIDEO
                out += Row(
                    c.getLong(0), c.getString(1) ?: "", c.getString(2) ?: "", c.getInt(3), c.getInt(4), c.getLong(5),
                    taken, c.getString(8), c.getString(9), video, if (video && !c.isNull(11)) c.getLong(11) else null,
                    if (cols.size > 12) c.getInt(12) == 1 else null,
                )
            }
        }
        return out
    }

    private fun photoJson(ctx: Context, r: Row, mediaLoc: Boolean, hit: List<Pair<String, Float>>?): JsonObject = jsonOf(
        "photo_id" to r.id.toString(),
        "media" to (if (r.video) "video" else "image"),
        "name" to r.name,
        "mime" to r.mime,
        "width" to r.width,
        "height" to r.height,
        "size" to r.size,
        "taken_at" to (if (r.taken > 0) NodeExecutor.iso(r.taken) else null),
        "album" to r.album,
        "source" to MediaRows.sourceOf(r.path, r.album),
        "favorite" to r.favorite,
        "duration_sec" to r.durationMs?.let { it / 1000 },
        "location" to (if (mediaLoc) MediaRows.location(ctx, r.id, r.video)?.let { (a, b) -> jsonOf("latitude" to a, "longitude" to b) } else null),
        "labels" to hit?.map { (t, c) -> jsonOf("label" to t, "confidence" to Math.round(c * 100) / 100.0) },
    ).let { o -> JsonObject(o.filterValues { it !is kotlinx.serialization.json.JsonNull }) }

    /** 512×512 缩略图跑 ML Kit 默认图像标签，返回置信度 ≥ 0.6 的 (标签, 置信度) */
    private suspend fun labelsOf(cr: ContentResolver, labeler: com.google.mlkit.vision.label.ImageLabeler, id: Long): List<Pair<String, Float>> {
        val bmp = cr.loadThumbnail(ContentUris.withAppendedId(IMAGES, id), Size(512, 512), null)
        try {
            val res = suspendCancellableCoroutine<List<com.google.mlkit.vision.label.ImageLabel>> { k ->
                labeler.process(InputImage.fromBitmap(bmp, 0))
                    .addOnSuccessListener { k.resume(it) }
                    .addOnFailureListener { k.resumeWithException(it) }
            }
            return res.filter { it.confidence >= LABEL_MIN }.map { it.text to it.confidence }
        } finally { bmp.recycle() }
    }

    // ---------------- photos.upload ----------------

    private data class Media(val name: String, val mime: String, val size: Long, val video: Boolean)

    private suspend fun upload(p: JsonObject, x: NodeCtx): JsonObject {
        val raw = list(p, "photo_ids")
        if (raw.isEmpty()) invalid("photo_ids 不能为空，填 photos.search 结果里的 photo_id")
        if (raw.size > UPLOAD_MAX) invalid("photo_ids 一次最多 $UPLOAD_MAX 个，当前 ${raw.size} 个，请分批")
        val ids = raw.distinct().map { it.toLongOrNull() ?: invalid("photo_id 不是有效的 id：$it") }
        App.graph.store.session() ?: fail("unavailable", "手机还没登录 Familiar，无法上传照片。")
        val mediaLoc = x.granted(Manifest.permission.ACCESS_MEDIA_LOCATION)

        // 先查出存在的照片 / 视频（名称、mime、大小），找不到的直接报 missing
        val found = withContext(Dispatchers.IO) { lookup(x.ctx.contentResolver, ids) }
        val todo = ids.filter { it in found }
        val missing = ids.filterNot { it in found }.map { it.toString() }
        if (todo.isEmpty()) fail("not_found", "手机相册里找不到这些照片（可能已删除，或用户只授权了部分照片）：${missing.joinToString(", ")}")

        val ctx = x.ctx.applicationContext
        prune(ctx)
        val job = UploadJob("pu_" + System.currentTimeMillis().toString(36) + "_" + (seq++).toString(36), todo, System.currentTimeMillis(), mediaLoc)
        jobs[job.id] = job
        ledger(ctx).save(job)
        start(ctx, job)
        return jsonOf(
            "upload_id" to job.id,
            "status" to "running",
            "total" to todo.size,
            "missing" to missing,
            "note" to "照片正在手机后台上传。稍等几秒后用 photos.upload_status（upload_id=${job.id}）查进度，完成后从 files 里取 file_id；不要重复调用 photos.upload。",
        )
    }

    private fun lookup(cr: ContentResolver, ids: List<Long>): Map<Long, Media> {
        val m = mutableMapOf<Long, Media>()
        if (ids.isEmpty()) return m
        val sel = "${MediaRows.mediaClause(null)} AND ${MediaStore.MediaColumns._ID} IN (${ids.joinToString(",") { "?" }})"
        cr.query(MediaRows.FILES, arrayOf(MediaStore.MediaColumns._ID, MediaStore.MediaColumns.DISPLAY_NAME, C_MIME, MediaStore.MediaColumns.SIZE, MediaRows.C_TYPE),
            sel, ids.map { it.toString() }.toTypedArray(), null)?.use { c ->
            while (c.moveToNext()) {
                val video = c.getInt(4) == MediaRows.TYPE_VIDEO
                m[c.getLong(0)] = Media(c.getString(1) ?: "${if (video) "video" else "photo"}_${c.getLong(0)}.${if (video) "mp4" else "jpg"}",
                    c.getString(2) ?: if (video) "video/mp4" else "image/jpeg", c.getLong(3), video)
            }
        }
        return m
    }

    /** 后台逐张传 job 里还没传的；每张传完存盘。stopped 了就不再起下一张。App 被杀时 finally 不跑，盘上留着 finished=false，下次查进度时接着传 */
    private fun start(ctx: Context, job: UploadJob) {
        job.running = true
        val led = ledger(ctx)
        scope.launch {
            try {
                val todo = job.remaining()
                val found = runCatching { lookup(ctx.contentResolver, todo) }.getOrDefault(emptyMap())
                val s = App.graph.store.session()
                for (id in todo) {
                    if (job.stopped) break
                    runCatching {
                        s ?: error("手机还没登录 Familiar")
                        val (name, mime, size, video) = found[id] ?: error("手机相册里找不到这张了（可能已删除）")
                        val f = dev.yoli.pam.service.WakeHold.hold(ctx) { sendChunked(ctx, s.coreUrl, s.accessToken, id, name, mime, size, video, job.original) }
                        f to name
                    }
                        .onSuccess { (f, name) -> job.files += jsonOf("photo_id" to id.toString(), "file_id" to f.str("file_id"), "name" to (f.str("name") ?: name), "url" to f.str("url")) }
                        .onFailure { e -> job.errors += jsonOf("photo_id" to id.toString(), "error" to (e.message ?: e.javaClass.simpleName)) }
                    job.done++
                    led.save(job)
                }
            } finally {
                job.finished = true
                job.running = false
                led.save(job)
            }
        }
    }

    /** 一张照片 / 视频走续传会话（/v1/uploads，同聊天附件；整传 /v1/files 已删）：断线从已收到的字节接着传；达到阈值且有 https 入口 / 局域网时走直连（AuthApi.bulkBases）。
     *  原图（setRequireOriginal）带 EXIF 时大小可能和记录的不同，会话大小按实际能读到的长度算 */
    private fun sendChunked(ctx: Context, coreUrl: String, token: String, id: Long, name: String, mime: String, size: Long, video: Boolean, original: Boolean): JsonObject {
        val base = MediaRows.uri(id, video)
        val uri: Uri = if (original) MediaStore.setRequireOriginal(base) else base
        val real = if (original) exactSize(ctx, uri, size) else size
        val att = dev.yoli.pam.net.Uploads.resumable(App.graph, uri, name, real, mime, if (video) "file" else "image", token, AuthApi.bulkBases(coreUrl, real), null)
            ?: error("上传被取消")
        return att.raw ?: jsonOf("file_id" to att.fileId, "name" to att.name, "url" to att.url)
    }

    /** 实际字节数：文件描述符给得出就用它，否则读一遍数；读不出用记录的大小 */
    private fun exactSize(ctx: Context, uri: Uri, recorded: Long): Long =
        runCatching { ctx.contentResolver.openAssetFileDescriptor(uri, "r")?.use { it.length }?.takeIf { it >= 0 } }.getOrNull()
            ?: runCatching { ctx.contentResolver.openInputStream(uri)?.use { i -> val b = ByteArray(64 * 1024); var n = 0L; while (true) { val r = i.read(b); if (r < 0) break; n += r }; n } }.getOrNull()
            ?: recorded

    // ---------------- photos.save / photos.save_status ----------------

    private class SaveJob(val id: String, val artifactId: String, val created: Long) {
        @Volatile var percent = 0
        @Volatile var result: JsonObject? = null
        @Volatile var error: String? = null
        val finished get() = result != null || error != null
    }

    private fun save(p: JsonObject, x: NodeCtx): JsonObject {
        val url = p.str("url")?.trim().orEmpty()
        val aid = Regex("^/v1/artifacts/([A-Za-z0-9_]+)/file$").find(url)?.groupValues?.get(1)
            ?: invalid("url 要是 Core 给的产物地址 /v1/artifacts/<id>/file，收到：$url")
        val name = p.str("name")?.trim()?.takeIf { it.isNotEmpty() } ?: invalid("缺少 name")
        val ext = name.substringAfterLast('.', "").lowercase()
        val mime = p.str("mime")?.trim()?.takeIf { it.isNotEmpty() } ?: dev.yoli.pam.net.FileTransfer.mimeOf(ext)
        val g = App.graph
        g.store.session() ?: fail("unavailable", "手机还没登录 Familiar，无法下载文件。")
        val info = dev.yoli.pam.net.FileTransfer.Info(aid, name, name, ext, mime, p.long("size") ?: 0, url, "", null, null, null, null)
        prune()
        val job = SaveJob("ps_" + System.currentTimeMillis().toString(36) + "_" + (seq++).toString(36), aid, System.currentTimeMillis())
        saves[job.id] = job
        val ctx = x.ctx.applicationContext
        val dir = MediaRows.saveDir(mime)
        scope.launch {
            runCatching {
                val f = dev.yoli.pam.net.FileTransfer.fetchNow(g, info)
                job.percent = 100
                val (shown, uri) = dev.yoli.pam.net.FileTransfer.saveToMedia(ctx, f, name, mime, dir)
                runCatching { f.delete() } // 已在相册里一份，缓存那份不留（视频动辄几十上百 MB）
                jsonOf("name" to shown, "relative_path" to dir, "uri" to uri.toString(), "mime" to mime)
            }.onSuccess { job.result = it }.onFailure { job.error = it.message ?: it.javaClass.simpleName }
        }
        return jsonOf(
            "save_id" to job.id, "status" to "running", "relative_path" to dir,
            "note" to "手机正在后台下载并存进 $dir。稍等再用 photos.save_status（save_id=${job.id}）查，done 了才算放好；不要重复调用。",
        )
    }

    private fun saveStatus(p: JsonObject): JsonObject {
        val id = p.str("save_id")?.trim()?.takeIf { it.isNotEmpty() } ?: invalid("缺少 save_id")
        val j = saves[id] ?: fail("not_found", "找不到这个 save_id（记录只在手机内存里，App 重启后会丢失）。需要的话重新调用 photos.save。")
        val st = when { j.result != null -> "done"; j.error != null -> "failed"; else -> "running" }
        val pct = (dev.yoli.pam.net.FileTransfer.state.value[j.artifactId] as? dev.yoli.pam.net.FileTransfer.Progress.Running)?.percent ?: j.percent
        val o = jsonOf("save_id" to j.id, "status" to st, "percent" to if (st == "done") 100 else pct, "error" to j.error)
        return JsonObject(o.filterValues { it !is kotlinx.serialization.json.JsonNull } + (j.result ?: JsonObject(emptyMap())))
    }

    // ---------------- photos.upload_status ----------------

    private fun job(id: String, x: NodeCtx): UploadJob =
        jobs[id] ?: ledger(x.ctx).load(id)?.also { jobs[id] = it }
        ?: fail("not_found", "找不到这个 upload_id（可能已过期清掉了）。需要的话重新调用 photos.upload。")

    private fun status(p: JsonObject, x: NodeCtx): JsonObject {
        val id = p.str("upload_id")?.trim()?.takeIf { it.isNotEmpty() } ?: invalid("缺少 upload_id")
        val j = job(id, x)
        var note: String? = null
        synchronized(j) {
            if (!j.running && !j.finished && !j.stopped) { // App 被杀过：盘上记着没传完，这个进程里没人在传
                j.resumed++
                note = "手机上的 Familiar 中途被关过，已传完 ${j.done} 张；剩下的 ${j.remaining().size} 张已接着传，稍等再查"
                start(x.ctx.applicationContext, j)
            }
        }
        return view(j, note)
    }

    private fun cancel(p: JsonObject, x: NodeCtx): JsonObject {
        val id = p.str("upload_id")?.trim()?.takeIf { it.isNotEmpty() } ?: invalid("缺少 upload_id")
        val j = job(id, x)
        if (j.status() !in setOf("running", "stopped") || j.remaining().isEmpty()) return view(j, "已经传完了，没有可停的")
        j.stopped = true
        ledger(x.ctx).save(j)
        return view(j, "已停下：正在传的这一张传完就停，没传的 ${j.remaining().size} 张不再传")
    }

    private fun view(j: UploadJob, note: String?): JsonObject {
        val files = synchronized(j.files) { j.files.toList() }
        val errors = synchronized(j.errors) { j.errors.toList() }
        val o = jsonOf("upload_id" to j.id, "status" to j.status(), "done" to j.done, "total" to j.total, "files" to files, "errors" to errors,
            "resumed" to j.resumed.takeIf { it > 0 }, "note" to note)
        return JsonObject(o.filterValues { it !is kotlinx.serialization.json.JsonNull })
    }

    /** 数组参数：接受 JSON 数组、JSON 数组字符串、逗号分隔字符串 */
    private fun list(p: JsonObject, key: String): List<String> {
        val v = p[key] ?: return emptyList()
        val el = if (v is JsonPrimitive && v.isString && v.content.trim().startsWith("["))
            runCatching { Json.parseToJsonElement(v.content) }.getOrElse { invalid("$key 不是有效的 JSON 数组") } else v
        return when (el) {
            is JsonArray -> el.mapNotNull { (it as? JsonPrimitive)?.contentOrNull?.trim() }
            is JsonPrimitive -> el.contentOrNull.orEmpty().split(',')
            else -> invalid("$key 应该是数组")
        }.map { it.trim() }.filter { it.isNotEmpty() }
    }

    companion object {
        // 用 getter 而不是静态字段：声明成非空 Uri 时 Kotlin 会在类初始化里做空检查，JVM 单测的 android 桩返回 null，
        // 整个 PhotosCommands 就初始化失败（PhoneModulesTest 要构造全部命令模块拿真实命令名）
        private val IMAGES: Uri get() = MediaStore.Images.Media.EXTERNAL_CONTENT_URI
        private const val C_TAKEN = MediaStore.MediaColumns.DATE_TAKEN
        private const val C_ADDED = MediaStore.MediaColumns.DATE_ADDED
        private const val C_MIME = MediaStore.MediaColumns.MIME_TYPE
        private const val C_BUCKET = MediaStore.MediaColumns.BUCKET_DISPLAY_NAME
        private const val C_PATH = MediaStore.MediaColumns.RELATIVE_PATH
        private val SOURCES = setOf("camera", "screenshots", "downloads", "other")
        private val VIDEO_EXT = setOf("mp4", "mov", "3gpp", "webm", "x-matroska")
        private const val LABEL_SCAN_MAX = 300
        private const val LABEL_MIN = 0.6f
        private const val UPLOAD_MAX = 50
        private const val JOB_KEEP_MS = 6 * 3600_000L

        /** 上传任务表：进程内共享（NodeExecutor 重建也能查到），保留 6 小时 */
        private val jobs = ConcurrentHashMap<String, UploadJob>()
        private val saves = ConcurrentHashMap<String, SaveJob>()
        private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        @Volatile private var seq = 0L

        private fun ledger(ctx: Context) = UploadLedger(java.io.File(ctx.filesDir, "photo_uploads"))

        private fun prune(ctx: Context? = null) {
            val now = System.currentTimeMillis()
            jobs.values.removeIf { it.finished && now - it.created > JOB_KEEP_MS }
            saves.values.removeIf { it.finished && now - it.created > JOB_KEEP_MS }
            ctx?.let { runCatching { ledger(it).prune(now, JOB_KEEP_MS) } }
        }
    }
}

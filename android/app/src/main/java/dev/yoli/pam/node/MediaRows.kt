// 相册媒体（照片 + 视频）的共用读法：photos.search / photos.upload / photos.meta_summary、PhotosWatcher、DataBackfill 都从 MediaStore.Files 按 media_type 查，
// 这样一次查询里图片和视频按拍摄时间混排、_ID 也是同一个序列（采集器的水位不用分两份）。视频的拍摄地点不在 EXIF 里，
// 用 MediaMetadataRetriever 读容器里的 ISO 6709 坐标（同样要 ACCESS_MEDIA_LOCATION，否则系统抹掉）。
// 坐标解析是纯逻辑，测试：android/app/src/test/java/dev/yoli/pam/node/MediaRowsTest.kt
package dev.yoli.pam.node

import android.Manifest
import android.content.ContentResolver
import android.content.ContentUris
import android.content.Context
import android.content.pm.PackageManager
import android.media.ExifInterface
import android.media.MediaMetadataRetriever
import android.net.Uri
import android.os.Build
import android.provider.MediaStore
import androidx.core.content.ContextCompat

object MediaRows {
    const val TYPE_IMAGE = MediaStore.Files.FileColumns.MEDIA_TYPE_IMAGE
    const val TYPE_VIDEO = MediaStore.Files.FileColumns.MEDIA_TYPE_VIDEO
    const val C_TYPE = MediaStore.Files.FileColumns.MEDIA_TYPE
    val FILES: Uri get() = MediaStore.Files.getContentUri(MediaStore.VOLUME_EXTERNAL)

    /** media 参数：image / video / all（默认） */
    val MEDIA = setOf("image", "video", "all")
    fun mediaClause(media: String?): String = when (media) {
        "image" -> "$C_TYPE = $TYPE_IMAGE"
        "video" -> "$C_TYPE = $TYPE_VIDEO"
        else -> "$C_TYPE IN ($TYPE_IMAGE, $TYPE_VIDEO)"
    }

    fun uri(id: Long, video: Boolean): Uri =
        ContentUris.withAppendedId(if (video) MediaStore.Video.Media.EXTERNAL_CONTENT_URI else MediaStore.Images.Media.EXTERNAL_CONTENT_URI, id)

    /** 读相册要的系统授权，任一给了就算（API 34+ 只选了部分也算，只能查到选中的） */
    fun permissions(): List<String> = when {
        Build.VERSION.SDK_INT >= 34 -> listOf(Manifest.permission.READ_MEDIA_IMAGES, Manifest.permission.READ_MEDIA_VIDEO, Manifest.permission.READ_MEDIA_VISUAL_USER_SELECTED)
        Build.VERSION.SDK_INT >= 33 -> listOf(Manifest.permission.READ_MEDIA_IMAGES, Manifest.permission.READ_MEDIA_VIDEO)
        else -> listOf(Manifest.permission.READ_EXTERNAL_STORAGE)
    }

    fun granted(ctx: Context): Boolean = permissions().any { ContextCompat.checkSelfPermission(ctx, it) == PackageManager.PERMISSION_GRANTED }

    /** 一类媒体能读到多少：ALL 全部；SELECTED 只有用户在系统框里选中的（API 34+「部分照片」）；NONE 系统一条都不给（查询照样返回 0 条，不报错） */
    enum class Reach { ALL, SELECTED, NONE }

    /** 图片、视频分开算（bugs-0.3.9.3 A14：只给了图片时查视频静默返回 0 条，模型据此说「相册里没有视频」） */
    data class Access(val images: Reach, val videos: Reach) {
        fun of(kind: String): Reach = if (kind == "video") videos else images
        val any: Boolean get() = images != Reach.NONE || videos != Reach.NONE

        companion object {
            fun of(sdk: Int, images: Boolean, video: Boolean, selected: Boolean): Access {
                if (sdk < 33) return (if (images) Reach.ALL else Reach.NONE).let { Access(it, it) } // READ_EXTERNAL_STORAGE 一项管两类
                val sel = sdk >= 34 && selected
                fun r(full: Boolean) = when { full -> Reach.ALL; sel -> Reach.SELECTED; else -> Reach.NONE }
                return Access(r(images), r(video))
            }
        }
    }

    fun reach(ctx: Context): Access {
        fun has(p: String) = ContextCompat.checkSelfPermission(ctx, p) == PackageManager.PERMISSION_GRANTED
        val sdk = Build.VERSION.SDK_INT
        return if (sdk < 33) Access.of(sdk, has(Manifest.permission.READ_EXTERNAL_STORAGE), false, false)
        else Access.of(sdk, has(Manifest.permission.READ_MEDIA_IMAGES), has(Manifest.permission.READ_MEDIA_VIDEO),
            sdk >= 34 && has(Manifest.permission.READ_MEDIA_VISUAL_USER_SELECTED))
    }

    /** 这次查询要的几类（media 参数：image / video / all）里，读不到的（NONE）和只能读到选中部分的（SELECTED） */
    data class Gate(val wanted: List<String>, val missing: List<String>, val selected: List<String>) {
        /** 要的全读不到：不能回「0 条」，要回缺权限 */
        val blocked: Boolean get() = missing.isNotEmpty() && missing.size == wanted.size
    }

    fun gate(a: Access, media: String?): Gate {
        val wanted = when (media) { "image" -> listOf("image"); "video" -> listOf("video"); else -> listOf("image", "video") }
        return Gate(wanted, wanted.filter { a.of(it) == Reach.NONE }, wanted.filter { a.of(it) == Reach.SELECTED })
    }

    fun kindLabel(kind: String): String = if (kind == "video") "视频" else "图片"

    /** 要的全读不到时给模型的话：说清是没权限、不是没有，手机上已经提示用户补开 */
    fun blockedMessage(g: Gate, asked: Boolean): String {
        val what = g.missing.joinToString("和", transform = ::kindLabel)
        return "permission_missing: ${g.missing.joinToString(",")}。手机没给 Familiar「$what」权限，系统一条$what 都不让读——这不代表相册里没有$what，不要这样告诉用户。" +
            (if (asked) "手机上已经弹出补开提示；" else "") + "请告诉用户在 Familiar 的 设置 › 权限 › 照片和视频 里点「去开启」允许$what（系统框里选「允许全部」），开好后再查。"
    }

    /** 部分读不到时并进结果的字段：permission_missing / access_note；都能读到时空 */
    fun partialNote(g: Gate): List<Pair<String, Any?>> {
        val out = mutableListOf<Pair<String, Any?>>()
        if (g.missing.isNotEmpty()) {
            val what = g.missing.joinToString("和", transform = ::kindLabel)
            out += "permission_missing" to g.missing
            out += "access_note" to "手机没给「$what」权限，结果里只有${g.wanted.filterNot { it in g.missing }.joinToString("和", transform = ::kindLabel)}；" +
                "没有$what 是因为读不到，不是相册里没有。要$what 请让用户在 设置 › 权限 › 照片和视频 里补开。"
        } else if (g.selected.isNotEmpty()) {
            out += "access_note" to "用户只允许 Familiar 读他在系统框里选中的部分照片 / 视频，结果只含这些；没找到不代表相册里没有。"
        }
        return out
    }

    /** 能读到哪些：变了（只给了图片 → 视频也给了）说明回填要从头再报 */
    fun access(ctx: Context): String = permissions().joinToString(",") {
        if (ContextCompat.checkSelfPermission(ctx, it) == PackageManager.PERMISSION_GRANTED) "1" else "0"
    }

    /** ISO 6709 坐标串（视频容器的 ©xyz / location，如 "+31.2304+121.4737/"、"+31.2304+121.4737+012.300/"）→ 纬度, 经度；(0,0) 和越界视为没有 */
    fun parseIso6709(s: String?): Pair<Double, Double>? {
        val m = Regex("""^\s*([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)""").find(s ?: return null) ?: return null
        val lat = m.groupValues[1].toDoubleOrNull() ?: return null
        val lon = m.groupValues[2].toDoubleOrNull() ?: return null
        if (lat !in -90.0..90.0 || lon !in -180.0..180.0 || (lat == 0.0 && lon == 0.0)) return null
        return lat to lon
    }

    /** 拍摄地点：图片读原图 EXIF，视频读容器坐标；没有 ACCESS_MEDIA_LOCATION 时系统会把 GPS 抹掉，调用方先判 */
    fun location(ctx: Context, id: Long, video: Boolean): Pair<Double, Double>? = runCatching {
        val u = MediaStore.setRequireOriginal(uri(id, video))
        if (video) {
            val r = MediaMetadataRetriever()
            try { r.setDataSource(ctx, u); parseIso6709(r.extractMetadata(MediaMetadataRetriever.METADATA_KEY_LOCATION)) } finally { runCatching { r.release() } }
        } else ctx.contentResolver.openInputStream(u)?.use { s ->
            val ll = FloatArray(2)
            if (ExifInterface(s).getLatLong(ll) && !(ll[0] == 0f && ll[1] == 0f)) ll[0].toDouble() to ll[1].toDouble() else null
        }
    }.getOrNull()

    fun maxId(cr: ContentResolver): Long = runCatching {
        cr.query(FILES, arrayOf(MediaStore.MediaColumns._ID), mediaClause(null), null, "${MediaStore.MediaColumns._ID} DESC")?.use { c ->
            if (c.moveToFirst()) c.getLong(0) else 0L
        } ?: 0L
    }.getOrDefault(0L)

    /** 采集器 / 回填上报的一条（数据源 photos）：Core ingest/android.py 的 photos 分支按这些字段渲染 */
    val ROW_COLS = arrayOf(
        MediaStore.MediaColumns._ID, MediaStore.MediaColumns.DISPLAY_NAME, MediaStore.MediaColumns.MIME_TYPE, MediaStore.MediaColumns.SIZE,
        MediaStore.MediaColumns.DATE_TAKEN, MediaStore.MediaColumns.DATE_ADDED, MediaStore.MediaColumns.BUCKET_DISPLAY_NAME,
        MediaStore.MediaColumns.RELATIVE_PATH, C_TYPE, MediaStore.MediaColumns.DURATION, MediaStore.MediaColumns.WIDTH, MediaStore.MediaColumns.HEIGHT,
        MediaStore.MediaColumns.DATE_MODIFIED,
    )

    /** photos.save 存回手机的位置（Familiar 做好的成片 / 图）：视频进 Movies/Familiar，图片进 Pictures/Familiar，别的进 Download/Familiar */
    const val SAVE_VIDEO_DIR = "Movies/Familiar/"
    const val SAVE_IMAGE_DIR = "Pictures/Familiar/"
    const val SAVE_FILE_DIR = "Download/Familiar/"
    fun saveDir(mime: String): String = when {
        mime.startsWith("video/") -> SAVE_VIDEO_DIR
        mime.startsWith("image/") -> SAVE_IMAGE_DIR
        else -> SAVE_FILE_DIR
    }

    /** 是 Familiar 自己存进去的（photos.save、聊天里存图）：不当「相册新增」上报，免得刚放回去的成片又触发一次 */
    fun ownSaved(path: String?): Boolean = path.orEmpty().trimEnd('/').let { p ->
        listOf(SAVE_VIDEO_DIR, SAVE_IMAGE_DIR, SAVE_FILE_DIR).any { p.equals(it.trimEnd('/'), true) || p.startsWith(it, true) }
    }

    fun sourceOf(path: String?, bucket: String?): String {
        val pth = path.orEmpty()
        return when {
            pth.contains("Screenshots", true) || bucket.equals("Screenshots", true) -> "screenshots"
            pth.startsWith("DCIM/Camera", true) || bucket == "Camera" -> "camera"
            pth.startsWith("Download", true) -> "downloads"
            else -> "other"
        }
    }

    /** ROW_COLS 那一行 → 上报条目 */
    fun item(ctx: Context, c: android.database.Cursor, mediaLoc: Boolean): kotlinx.serialization.json.JsonObject {
        val id = c.getLong(0)
        val video = c.getInt(8) == TYPE_VIDEO
        val taken = if (c.isNull(4) || c.getLong(4) <= 0) c.getLong(5) * 1000 else c.getLong(4)
        val loc = if (mediaLoc) location(ctx, id, video) else null
        val o = dev.yoli.pam.proto.jsonOf(
            "photo_id" to id.toString(),
            "media" to (if (video) "video" else "image"),
            "name" to (c.getString(1) ?: ""),
            "mime" to c.getString(2),
            "size" to c.getLong(3),
            "taken_at" to (if (taken > 0) NodeExecutor.iso(taken) else null),
            // 进相册的时间：拍了几小时后才导入 / 传进来的一批，对 Core 来说新到的是这一刻（触发看它算不算新材料）
            "added_at" to (if (!c.isNull(5) && c.getLong(5) > 0) NodeExecutor.iso(c.getLong(5) * 1000) else null),
            // 文件原始信息：最后修改时间、所在文件夹（相对路径）。Core 渲染进给模型看的「文件创建时间…」那一行；旧 Core 不认这两个键，当没有
            "modified_at" to (if (!c.isNull(12) && c.getLong(12) > 0) NodeExecutor.iso(c.getLong(12) * 1000) else null),
            "path" to c.getString(7),
            "album" to c.getString(6),
            "source" to sourceOf(c.getString(7), c.getString(6)),
            "duration_ms" to (if (video && !c.isNull(9)) c.getLong(9) else null),
            "width" to c.getInt(10),
            "height" to c.getInt(11),
            "location" to loc?.let { (a, b) -> dev.yoli.pam.proto.jsonOf("latitude" to a, "longitude" to b) },
            "change" to "insert",
        )
        return kotlinx.serialization.json.JsonObject(o.filterValues { it !is kotlinx.serialization.json.JsonNull })
    }
}

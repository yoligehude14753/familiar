// 读图（docs/design/portrait.md §A）里不碰系统的那部分规则：截图 / 照片怎么分、这一轮读哪几张、什么条件下才读、上报条目和水位怎么拼、解码和缩图的尺寸。
// 用法：ImageReader 每一轮把 MediaStore 的行、系统状态、本机已读记录当参数传进来；这里全是纯函数。
// 测试：android/app/src/test/java/dev/yoli/pam/node/ImageRulesTest.kt
package dev.yoli.pam.node

import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlin.math.roundToInt

object ImageRules {
    /** Core 数据源 id（A.2）：platform=android，origin_kind=image */
    const val SHOTS = "android.screenshots"
    const val PICS = "android.pictures"
    val SOURCES = listOf(SHOTS, PICS)

    /** 一轮最多读几张、两轮至少隔多久（A.4） */
    const val BATCH = 8
    const val GAP_MS = 10 * 60_000L
    /** 电量低于这个百分比不读 */
    const val MIN_BATTERY = 20
    /** 长边小于这个像素数的不读（图标、表情） */
    const val MIN_EDGE = 320
    /** 传给 Core 的缩图：长边、JPEG 质量、字节上限（A.3） */
    const val MAX_EDGE = 1568
    const val JPEG_QUALITY = 70
    const val MAX_BYTES = 3 * 1024 * 1024
    /** 一张图取出的文字最多报这么多字 */
    const val TEXT_MAX = 6000
    /** 取文字用的解码结果最多这么多像素（4096×3072）：普通截图和 1200 万像素照片是原图，更大的按 2 的幂降采样（一张位图约 48 MB 封顶） */
    const val OCR_MAX_PIXELS = 4096L * 3072

    /** 本机已读记录里一张图的状态：已上报 / 因敏感跳过（不出设备）/ 读不了（解不开、解出来太小、取文字出错） */
    const val READ = 1
    const val SENSITIVE = 2
    const val UNREADABLE = 3

    /** MediaStore 里的一张图。taken = 拍摄 / 截屏时间（毫秒，没有就用进相册时间）；added = 进相册时间（毫秒） */
    data class Img(
        val id: Long, val name: String, val mime: String?, val path: String?, val bucket: String?,
        val width: Int, val height: Int, val taken: Long, val added: Long,
        /** 文件原始信息（Core 的 file_origin）：系统真记过的拍摄时间（毫秒，没有 = 0，taken 在没有时回退到 added）、最后修改时间（毫秒）、字节数 */
        val takenRaw: Long = 0L, val modified: Long = 0L, val bytes: Long = 0L,
    )

    // ---------------- 哪些读、算截图还是照片 ----------------

    /** Familiar 自己的包名前缀（cn / global 渠道同前缀） */
    const val SELF_APP = "dev.yoli.pam"

    /** 不读的（A.4）：GIF、Familiar 自己存进去的、截自 Familiar 自己界面的（内容本来就在会话里）、已知长边不足 320 的（尺寸未知的留到解码时再看） */
    fun eligible(i: Img): Boolean = !(i.mime.equals("image/gif", true) || i.name.endsWith(".gif", true)) &&
        !MediaRows.ownSaved(i.path) && appOf(i.name)?.startsWith(SELF_APP) != true &&
        !(i.width > 0 && i.height > 0 && maxOf(i.width, i.height) < MIN_EDGE)

    /** 长图（长边超过短边 4 倍）：缩到长边 1568 之后字小得认不出，不传图，只报端上在原图上取出的文字（Core 也按这条不给模型看图，A.5 第 7 条） */
    const val MAX_ASPECT = 4
    fun tooLong(w: Int, h: Int): Boolean = w > 0 && h > 0 && maxOf(w, h) > MAX_ASPECT * minOf(w, h)

    private val SHOT_DIR = Regex("截屏|截图")
    private val SHOT_NAME = Regex("^(screenshot|screen shot|截屏|截图|cleanshot)", RegexOption.IGNORE_CASE)

    /** 截图还是照片（A.2，按顺序）：所在文件夹 → 文件名 → 尺寸等于这台设备的屏幕（或其整数倍、竖横互换）且没有相机信息 → 其余算照片。
     *  screens：这台设备屏幕的像素尺寸（各显示模式）；hasCamera(id)：EXIF 里有没有相机厂商 / 机型，只在前两条都没判出来、尺寸又对得上时才问 */
    fun isScreenshot(i: Img, screens: List<Pair<Int, Int>>, hasCamera: (Long) -> Boolean): Boolean = when {
        MediaRows.sourceOf(i.path, i.bucket) == "screenshots" || SHOT_DIR.containsMatchIn(i.path.orEmpty()) || SHOT_DIR.containsMatchIn(i.bucket.orEmpty()) -> true
        SHOT_NAME.containsMatchIn(i.name) -> true
        screenSized(i.width, i.height, screens) -> !hasCamera(i.id)
        else -> false
    }

    fun screenSized(w: Int, h: Int, screens: List<Pair<Int, Int>>): Boolean {
        fun multiple(sw: Int, sh: Int) = sw > 0 && sh > 0 && w % sw == 0 && h % sh == 0 && w / sw == h / sh
        return w > 0 && h > 0 && screens.any { (sw, sh) -> multiple(sw, sh) || multiple(sh, sw) }
    }

    private val APP_IN_NAME = Regex("_([A-Za-z][A-Za-z0-9_]*(?:\\.[A-Za-z][A-Za-z0-9_]*)+)$")

    /** 截图文件名里带的包名（小米、华为等：Screenshot_2026-11-10-21-03-11-123_com.tencent.mm.jpg），没有返回 null */
    fun appOf(name: String): String? = APP_IN_NAME.find(name.substringBeforeLast('.'))?.groupValues?.get(1)

    // ---------------- 这一轮读哪几张 ----------------

    /** 这一轮读哪几张（A.4）。shots / pics：各源还没读过的图（读取关着的源传空表）；base：这个源开始读的时刻，之后进相册的算新增。
     *  顺序：新增的截图、新增的照片插在最前，然后存量截图读到底才轮到存量照片；每段里先近后远。返回 (图, 源 id) */
    fun pick(shots: List<Img>, pics: List<Img>, baseShots: Long, basePics: Long, limit: Int = BATCH): List<Pair<Img, String>> {
        val recent = compareByDescending<Img> { it.taken }.thenByDescending { it.id }
        val (newS, oldS) = shots.sortedWith(recent).partition { it.added > baseShots }
        val (newP, oldP) = pics.sortedWith(recent).partition { it.added > basePics }
        return (newS.map { it to SHOTS } + newP.map { it to PICS } + oldS.map { it to SHOTS } + oldP.map { it to PICS }).take(limit)
    }

    // ---------------- 什么时候才读 ----------------

    /** 系统状态：wifi = 连着不按流量计费的 Wi-Fi；charging = 插着电；screenOff = 熄屏；battery = 电量百分比（读不到是 -1） */
    data class Sys(val wifi: Boolean, val charging: Boolean, val screenOff: Boolean, val battery: Int)

    /** 现在能不能读（A.4）：能读返回 null，否则返回在等什么（水位里的 wait）：permission 相册没授权 / wifi 没连 Wi-Fi / charging 电量不到 20%，或既没充电也没熄屏 */
    fun waitFor(granted: Boolean, s: Sys): String? = when {
        !granted -> "permission"
        !s.wifi -> "wifi"
        s.battery in 0 until MIN_BATTERY -> "charging"
        !s.charging && !s.screenOff -> "charging"
        else -> null
    }

    // ---------------- 上报的一条（A.3 第 3 条）----------------

    /** 文字识别的若干行 → 一行一行的正文 */
    fun joinLines(lines: List<String>): String = lines.map { it.trim() }.filter { it.isNotEmpty() }.joinToString("\n")

    /** 两套识别结果取文字多的那份（比去掉空白后的字数；一样多取前一份） */
    fun richer(a: String, b: String): String = if (b.count { !it.isWhitespace() } > a.count { !it.isWhitespace() }) b else a

    fun clip(text: String): String = text.trim().take(TEXT_MAX)

    /** 拍摄地点写成「纬度,经度」，四位小数 */
    fun place(lat: Double, lon: Double): String = String.format(java.util.Locale.US, "%.4f,%.4f", lat, lon)

    /** EXIF 的 DateTimeOriginal（"2024:12:02 12:18:18"，没有时区）+ 可选的 OffsetTimeOriginal（"+08:00"）→ 毫秒；没写、格式不对返回 null。
     *  没有偏移按 zone（默认本机时区）算：EXIF 只记相机当时的墙上时间 */
    fun exifMillis(s: String?, offset: String? = null, zone: java.util.TimeZone = java.util.TimeZone.getDefault()): Long? {
        val t = s?.trim().orEmpty()
        if (!Regex("^\\d{4}:\\d{2}:\\d{2} \\d{2}:\\d{2}:\\d{2}$").matches(t) || t.startsWith("0000")) return null
        val tz = offset?.trim()?.takeIf { Regex("^[+-]\\d{2}:\\d{2}$").matches(it) }?.let { java.util.TimeZone.getTimeZone("GMT$it") } ?: zone
        return runCatching {
            java.text.SimpleDateFormat("yyyy:MM:dd HH:mm:ss", java.util.Locale.US).apply { timeZone = tz; isLenient = false }.parse(t)?.time
        }.getOrNull()?.takeIf { it > 0 }
    }

    /** 上报条目里可选的 `file` 对象（Core ingest/file_origin.py 认的键，时间一律 epoch 秒）：created_at = 文件创建 / 拍摄 / 截图时间（系统记的拍摄时间 →
     *  EXIF DateTimeOriginal → 进相册时间，端上拿得到的最早的那个）、taken_at、exif_at、added_at、modified_at、size_bytes、mime、path（所在文件夹，如
     *  Pictures/Screenshots/）。拿不到的键不写；旧 Core 不认这个键，当没有 */
    fun file(i: Img, exifAt: Long? = null): JsonObject {
        fun sec(ms: Long?): Long? = ms?.takeIf { it > 0 }?.let { it / 1000 }
        val created = sec(i.takenRaw) ?: sec(exifAt) ?: sec(i.added)
        val o = jsonOf(
            "created_at" to created, "taken_at" to sec(i.takenRaw), "exif_at" to sec(exifAt), "added_at" to sec(i.added), "modified_at" to sec(i.modified),
            "size_bytes" to i.bytes.takeIf { it > 0 }, "mime" to i.mime?.takeIf { it.isNotBlank() }, "path" to i.path?.takeIf { it.isNotBlank() },
        )
        return JsonObject(o.filterValues { it !is JsonNull })
    }

    /** `[meta] k=v; …` 行，键按字母序（同 Mac 采集层）：type 必有；ocr=none 表示取过文字、确实没有字。值里的分号和换行换成空格 */
    fun metaLine(type: String, name: String, album: String?, width: Int, height: Int, app: String?, place: String?, noText: Boolean): String {
        val m = sortedMapOf<String, String>("type" to type)
        fun put(k: String, v: String?) { v?.replace(Regex("[;\\r\\n]+"), " ")?.trim()?.takeIf { it.isNotEmpty() }?.let { m[k] = it } }
        put("name", name)
        put("album", album)
        if (width > 0 && height > 0) m["size"] = "${width}x$height"
        put("app", app)
        put("place", place)
        if (noText) m["ocr"] = "none"
        return "[meta] " + m.entries.joinToString("; ") { "${it.key}=${it.value}" }
    }

    /** 一张图一条观察。text = 取出的文字；rawRef = Core 收下缩图后给的引用（只报文字、没传图时是 null，不带这个键）；
     *  width / height = 原图摆正后的尺寸；place 只有照片才有 */
    fun item(i: Img, source: String, text: String, rawRef: String?, width: Int, height: Int, place: String?, file: JsonObject? = null): JsonObject {
        val shot = source == SHOTS
        val body = clip(text)
        val meta = metaLine(if (shot) "screenshot" else "photo", i.name, i.bucket, width, height, if (shot) appOf(i.name) else null, place, body.isEmpty())
        val o = jsonOf("kind" to "image", "observed_at" to i.taken, "raw_ref" to rawRef, "dedup_key" to "image:${i.id}", "text" to "$body\n$meta", "file" to file?.takeIf { it.isNotEmpty() })
        return JsonObject(o.filterValues { it !is JsonNull })
    }

    /** sources.list 的一行对这部手机的读取开关：整源开着、且数据源页里这部那一行（devices）没关（同 Mac 的 IngestFlags.readOn）。
     *  只看整源的话，单关这部时 Core 不收、手机却照读照传，每轮白做一遍取字和传图 */
    fun readOn(src: JsonObject?, device: String): Boolean {
        if (src?.bool("read_enabled") != true) return false
        return src.objs("devices").firstOrNull { it.str("device_id") == device }?.bool("read_enabled") ?: true
    }

    // ---------------- 水位（A.3 第 4 条）----------------

    /** 一个源的进度：done 已读张数（含跳过的、读不了的）、total 这个源一共多少张、skipped 因敏感跳过的张数、oldest 已读到的最早一张的时间（毫秒） */
    data class Stats(val done: Int, val total: Int, val skipped: Int, val oldest: Long?)

    /** all：这个源现在所有该读的图；states：本机已读记录（图 id → 状态） */
    fun stats(all: List<Img>, states: Map<Long, Int>): Stats {
        var done = 0
        var skipped = 0
        var oldest: Long? = null
        for (i in all) {
            val st = states[i.id] ?: continue
            done++
            if (st == SENSITIVE) skipped++
            if (i.taken > 0 && (oldest == null || i.taken < oldest)) oldest = i.taken
        }
        return Stats(done, all.size, skipped, oldest)
    }

    /** 相册没授权时数不了：沿用 Core 那边上一份水位里的数 */
    fun statsOf(cursor: JsonObject?): Stats = Stats(
        cursor?.str("done")?.toIntOrNull() ?: 0, cursor?.str("total")?.toIntOrNull() ?: 0,
        cursor?.str("skipped")?.toIntOrNull() ?: 0, cursor?.str("oldest")?.toLongOrNull(),
    )

    /** 条件满足时的 state：读到底了 done，否则 reading */
    fun readState(s: Stats): String = if (s.done >= s.total) "done" else "reading"

    /** 水位，值全是字符串。state：reading / waiting / done；wait 只在 waiting 时有；at = 这次上报时间（毫秒） */
    fun cursor(s: Stats, state: String, wait: String?, at: Long): JsonObject = JsonObject(buildMap {
        put("done", JsonPrimitive(s.done.toString()))
        put("total", JsonPrimitive(s.total.toString()))
        put("skipped", JsonPrimitive(s.skipped.toString()))
        s.oldest?.let { put("oldest", JsonPrimitive(it.toString())) }
        put("state", JsonPrimitive(state))
        wait?.let { put("wait", JsonPrimitive(it)) }
        put("at", JsonPrimitive(at.toString()))
    })

    /** 除了上报时间都一样：没有新图时不用再报一次 */
    fun sameProgress(old: JsonObject?, new: JsonObject): Boolean = old != null && old.filterKeys { it != "at" } == new.filterKeys { it != "at" }

    // ---------------- 解码与缩图 ----------------

    /** 解码时的降采样倍数（2 的幂）：像素数压到 maxPixels 以内 */
    fun sampleFor(w: Int, h: Int, maxPixels: Long = OCR_MAX_PIXELS): Int {
        var s = 1
        while ((w / s).toLong() * (h / s) > maxPixels) s *= 2
        return s
    }

    /** 缩图尺寸：长边不超过 maxEdge，比例不变，不放大 */
    fun fit(w: Int, h: Int, maxEdge: Int = MAX_EDGE): Pair<Int, Int> {
        val long = maxOf(w, h)
        if (long <= maxEdge) return w to h
        val k = maxEdge.toDouble() / long
        return maxOf(1, (w * k).roundToInt()) to maxOf(1, (h * k).roundToInt())
    }

    /** EXIF 方向 → 顺时针要转多少度才摆正（只认旋转，镜像不管） */
    fun rotationOf(orientation: Int): Int = when (orientation) { 3 -> 180; 6 -> 90; 8 -> 270; else -> 0 }
}

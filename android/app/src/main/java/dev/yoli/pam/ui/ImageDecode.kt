// 聊天图片解码（media-images M2 M3 M7）：ImageDecoder 按 EXIF 转正、能解 HEIC 与（API 31+）AVIF；目标尺寸按“宽度上限 + 像素上限”算，
// 网格按显示比例裁（长图从顶部）；GIF / 动画 WebP 得到 AnimatedImageDrawable（系统“移除动画”时只取第一帧）；静态图进进程内 LruCache。
// 用法：ImageDecode.decode(file, Spec.single) / cached(key) / sniff(file)；聊天白名单 ImageDecode.isChatImage(name)。
package dev.yoli.pam.ui

import android.graphics.Bitmap
import android.graphics.ImageDecoder
import android.graphics.drawable.AnimatedImageDrawable
import android.graphics.drawable.Drawable
import android.os.Build
import android.util.LruCache
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import java.io.File
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt
import kotlin.math.sqrt

object ImageDecode {
    /** 聊天里当图片画的后缀（与 web CHAT_IMAGE_EXT 同一份）；avif 要 API 31，svg / tiff 照文件卡显示 */
    val CHAT_EXT: Set<String> = buildSet {
        addAll(listOf("png", "jpg", "jpeg", "gif", "webp", "bmp", "heic", "heif"))
        if (Build.VERSION.SDK_INT >= 31) add("avif")
    }
    fun isChatImage(name: String?) = name != null && name.substringAfterLast('.', "").lowercase() in CHAT_EXT

    /**
     * 解码规格：maxW 宽度上限（byShort 时按短边）、maxPixels 总像素上限；crop = 显示比例范围，超出就裁（长图从顶部、宽图居中）；
     * lowRam = 不透明图允许 RGB_565（查看器用，省一半内存）。tag 进缓存键。
     */
    data class Spec(val maxW: Int, val maxPixels: Long, val crop: ClosedFloatingPointRange<Float>?, val byShort: Boolean, val lowRam: Boolean, val tag: String) {
        companion object {
            /** 网格单张：宽 ≤ 1080px，比例夹 0.4–3 */
            val single = Spec(1080, 1080L * 2700, 0.4f..3f, byShort = false, lowRam = false, tag = "single")
            /** 多图每格：短边 ≤ 540px，裁成方格 */
            val cell = Spec(540, 8_000_000, 1f..1f, byShort = true, lowRam = false, tag = "cell")
            /** 查看器：宽 ≤ 屏宽×2、总像素 ≤ 1600 万，不裁 */
            fun viewer(screenW: Int) = Spec(screenW * 2, 16_000_000, null, byShort = false, lowRam = true, tag = "viewer${screenW * 2}")
        }
    }

    /** 解出的图：静态 bmp 或动图 anim（二选一）；ratio = 原图显示宽高比（裁之前），mime 为文件头嗅探出的真实类型 */
    class Pic(val bmp: ImageBitmap?, val anim: Drawable?, val ratio: Float, val mime: String, val bytes: Int)

    private val cache = object : LruCache<String, Pic>((Runtime.getRuntime().maxMemory() / 1024 / 8).toInt()) {
        override fun sizeOf(key: String, value: Pic) = (value.bytes / 1024).coerceAtLeast(1)
    }
    fun cached(key: String): Pic? = cache.get(key)

    /** 文件头嗅探：真实 mime 与后缀（保存 / 分享用，不按名字猜） */
    fun sniff(f: File): Pair<String, String> {
        val h = ByteArray(32)
        val n = runCatching { f.inputStream().use { it.read(h) } }.getOrDefault(0)
        fun at(i: Int, s: String) = n >= i + s.length && s.indices.all { h[i + it] == s[it].code.toByte() }
        return when {
            n >= 4 && h[0] == 0x89.toByte() && at(1, "PNG") -> "image/png" to "png"
            n >= 3 && h[0] == 0xFF.toByte() && h[1] == 0xD8.toByte() -> "image/jpeg" to "jpg"
            at(0, "GIF8") -> "image/gif" to "gif"
            at(0, "RIFF") && at(8, "WEBP") -> "image/webp" to "webp"
            at(0, "BM") -> "image/bmp" to "bmp"
            at(4, "ftypavif") || at(4, "ftypavis") -> "image/avif" to "avif"
            at(4, "ftyp") -> "image/heic" to "heic"
            else -> f.extension.lowercase().ifBlank { "png" }.let { e -> (android.webkit.MimeTypeMap.getSingleton().getMimeTypeFromExtension(e) ?: "image/png") to e }
        }
    }

    /** 按 spec 解码；still = 动图也只取第一帧（系统“移除动画”）。静态图放进缓存（key 由调用方给）。失败返回 null */
    fun decode(f: File, spec: Spec, still: Boolean, key: String?): Pic? = runCatching {
        val (mime, _) = sniff(f)
        val listener = ImageDecoder.OnHeaderDecodedListener { dec, info, _ ->
            val w = info.size.width.toFloat(); val h = info.size.height.toFloat()
            val edge = if (spec.byShort) min(w, h) else w
            val k = min(1f, min(sqrt(spec.maxPixels / (w * h)), spec.maxW / edge))
            if (k < 1f) dec.setTargetSize(max(1, (w * k).roundToInt()), max(1, (h * k).roundToInt()))
            dec.allocator = ImageDecoder.ALLOCATOR_SOFTWARE // Compose ImageBitmap 要软件位图
            if (spec.lowRam) dec.memorySizePolicy = ImageDecoder.MEMORY_POLICY_LOW_RAM
        }
        val src = ImageDecoder.createSource(f)
        if (!still && (mime == "image/gif" || mime == "image/webp")) {
            val d = ImageDecoder.decodeDrawable(src, listener)
            if (d is AnimatedImageDrawable) return@runCatching Pic(null, d, d.intrinsicWidth.toFloat() / max(1, d.intrinsicHeight), mime, 0)
        }
        val full = ImageDecoder.decodeBitmap(src, listener) // 位图已按 EXIF 转正
        val ratio = full.width.toFloat() / full.height
        val bmp = spec.crop?.let { cropTo(full, ratio, it) } ?: full
        Pic(bmp.asImageBitmap(), null, ratio, mime, bmp.allocationByteCount).also { p -> if (key != null) cache.put(key, p) }
    }.getOrNull()

    /** 比例超出 range 时裁：太高从顶部裁（长截图开头最有信息量），太宽居中裁 */
    private fun cropTo(b: Bitmap, ratio: Float, range: ClosedFloatingPointRange<Float>): Bitmap {
        val r = ratio.coerceIn(range.start, range.endInclusive)
        if (r == ratio) return b
        return if (ratio < r) Bitmap.createBitmap(b, 0, 0, b.width, max(1, (b.width / r).roundToInt()).coerceAtMost(b.height))
            .also { if (it !== b) b.recycle() }
        else {
            val w = max(1, (b.height * r).roundToInt()).coerceAtMost(b.width)
            Bitmap.createBitmap(b, (b.width - w) / 2, 0, w, b.height).also { if (it !== b) b.recycle() }
        }
    }
}

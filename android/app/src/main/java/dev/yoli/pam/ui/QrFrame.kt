// 扫码加入的「认二维码」纯逻辑（无 Android 依赖，单测见 QrFrameTest）：
// - QrFrame：从相机一帧的亮度平面（Y）里认 QR——先认画面中央的取景区（小而清楚，快），认不出再认整帧；原图 + 反色各试一次；
//   二值化两档（HybridBinarizer 局部自适应 → GlobalHistogramBinarizer 整体直方图兜底），TRY_HARDER，只认 QR。
//   decodeRgb 给「相册选图」复用同一套解码器（像素数组 → 亮度 → 同一条二值化链）。
// - ScanPolicy：认到的文字算不算「我们的加入链接」、多久没认出来就提示「还可以粘贴链接」、相机权限几种状态各给什么引导。
// - PreviewMath / FocusMath：预览铺满取景框的缩放、点按对焦点换算成传感器坐标。
// 实时预览流连续扫描的相机部分在 QrCamera.kt（Camera2，不引入新依赖）。
package dev.yoli.pam.ui

import com.google.zxing.BarcodeFormat
import com.google.zxing.Binarizer
import com.google.zxing.BinaryBitmap
import com.google.zxing.DecodeHintType
import com.google.zxing.LuminanceSource
import com.google.zxing.MultiFormatReader
import com.google.zxing.PlanarYUVLuminanceSource
import com.google.zxing.common.GlobalHistogramBinarizer
import com.google.zxing.common.HybridBinarizer
import dev.yoli.pam.net.JoinLink

object QrFrame {
    /** 取景区占画面短边的比例（界面上的扫描框画成同样大小，居中） */
    const val FINDER_RATIO = 0.8f

    /** 一帧上依次试哪几块：0 = 中央取景区，1 = 整帧。相机每帧只试一块、轮流来，单帧耗时减半，两块都有机会 */
    const val REGIONS = 2

    /** 一块画面要试几遍：2 档二值化 × (原图、反色)。见 [decodeSource] 的顺序说明 */
    const val PASSES = 4

    private val hints = mapOf(DecodeHintType.TRY_HARDER to true, DecodeHintType.POSSIBLE_FORMATS to listOf(BarcodeFormat.QR_CODE))

    /** 中央取景区 (left, top, side)；整帧 (0, 0, w, h)。返回 left, top, width, height */
    fun region(index: Int, w: Int, h: Int): IntArray {
        if (index % REGIONS == 1) return intArrayOf(0, 0, w, h)
        val side = (minOf(w, h) * FINDER_RATIO).toInt().coerceAtLeast(1)
        return intArrayOf((w - side) / 2, (h - side) / 2, side, side)
    }

    /** [luma] 是 rowStride × h 的亮度平面（rowStride ≥ w）；[regionIndex] 见 [region]。认不出返回 null（不抛） */
    fun decode(luma: ByteArray, rowStride: Int, w: Int, h: Int, regionIndex: Int): String? {
        val r = region(regionIndex, w, h)
        val src = runCatching { PlanarYUVLuminanceSource(luma, rowStride, h, r[0], r[1], r[2], r[3], false) }.getOrNull() ?: return null
        return decodeSource(src)
    }

    /** 亮度平面（w×h，无行距）→ 认码；相册截图 / 拍照照片都走这里，和相机帧共用同一条二值化链 */
    internal fun decodeLuma(luma: ByteArray, w: Int, h: Int): String? {
        if (w <= 0 || h <= 0 || luma.size < w * h) return null
        val src = runCatching { PlanarYUVLuminanceSource(luma, w, h, 0, 0, w, h, false) }.getOrNull() ?: return null
        return decodeSource(src)
    }

    /** ARGB 像素（Bitmap.getPixels 那种每像素一个 Int）→ 认码。相册选图复用同一个解码器：不用为「从相册加」另写一套。
     *  [pixels].size 至少要 w×h；不够直接返回 null（不越界读）。 */
    fun decodeRgb(pixels: IntArray, w: Int, h: Int): String? {
        if (w <= 0 || h <= 0 || pixels.size < w * h) return null
        val lum = ByteArray(w * h)
        for (i in 0 until w * h) {
            val p = pixels[i]
            lum[i] = (((p shr 16 and 255) * 306 + (p shr 8 and 255) * 601 + (p and 255) * 117) shr 10).toByte()
        }
        return decodeLuma(lum, w, h)
    }

    /** 两条二值化、各自原图 + 反色，依次试：
     *  1) HybridBinarizer：按邻域自适应阈值，正常光照 / 纸张上最快最准（老路径，顺序不动）；
     *  2) GlobalHistogramBinarizer：整幅一个直方图阈值。电脑屏幕高反光、摩尔纹、截图里大片纯色底时，局部阈值会把码眼糊成一片黑
     *     或一片白，整幅阈值反而认得出来——「拍屏幕扫不上、截图能扫」的那类码靠它兜底。
     *  认不到就返回 null（不抛）；reader 每次 decode 前 reset，避免上一遍的状态污染下一遍。 */
    internal fun decodeSource(src: LuminanceSource): String? {
        val reader = MultiFormatReader().apply { setHints(hints) }
        val inverted = runCatching { src.invert() }.getOrNull()
        val sources = listOfNotNull(src, inverted)
        // 外层是二值化档位：先把老的 Hybrid 两遍跑完（原图 + 反色），再上 Global 两遍兜底——老路径的实际顺序和耗时不变
        for (b in binarizers(sources)) {
            runCatching { reader.decodeWithState(BinaryBitmap(b)) }.getOrNull()?.text?.let { return it }
            reader.reset()
        }
        return null
    }

    /** 只跑第 [index] 档：0 Hybrid 原图、1 Hybrid 反色、2 Global 原图、3 Global 反色。
     *  单测用它分别证明「两档都在链路里、各自都能解出码」——不靠某张刻意做的图恰好只有一档认得出（那种图不稳定）。 */
    internal fun decodePass(src: LuminanceSource, index: Int): String? {
        val b = binarizers(listOfNotNull(src, runCatching { src.invert() }.getOrNull())).getOrNull(index) ?: return null
        val reader = MultiFormatReader().apply { setHints(hints) }
        return runCatching { reader.decodeWithState(BinaryBitmap(b)) }.getOrNull()?.text
    }

    /** 两档二值化 × 每一块画面（原图、反色），顺序即优先级：Hybrid 原图 → Hybrid 反色 → Global 原图 → Global 反色 */
    private fun binarizers(sources: List<LuminanceSource>): List<Binarizer> {
        val out = ArrayList<Binarizer>(sources.size * 2)
        for (s in sources) out.add(HybridBinarizer(s))
        for (s in sources) out.add(GlobalHistogramBinarizer(s))
        return out
    }
}

object ScanPolicy {
    /** 扫了这么久还没认到加入链接，就在取景框下面提示「还可以粘贴链接」 */
    const val PASTE_HINT_AFTER_MS = 15_000L

    /** 认出的内容算什么：Join = 加入链接（带出整条链接）；Compute = 算力链接（手机只提示回电脑打开，不消费）；Foreign = 别的码 / 链接残缺 */
    sealed interface Hit { data class Join(val link: String) : Hit; data object Compute : Hit; data object Foreign : Hit }

    fun classify(text: String?): Hit {
        // 算力链接（https://<站点>/s#FAMILIAR-… 或 familiar://share?code=…）先认出来：手机端不兑换、不暂存，只提示回电脑上打开
        if (ShareCode.fromLink(text) != null) return Hit.Compute
        // 和「粘贴链接」那一层用**同一个**判定（JoinLink.find / parse 的默认重载：本档 + 同族 + 构建期注入的历史别名，深链与网页两种写法都认）。
        // 以前这里按本档 scheme 严格判定，于是同一张二维码「粘贴能过、扫码判 Foreign」——同一个码两个结论，用户没法理解。
        val link = JoinLink.find(text)
        return if (link != null && JoinLink.parse(link) != null) Hit.Join(link) else Hit.Foreign
    }

    enum class Hint { None, Foreign, Paste }

    /** 取景框下面那一行提示：刚扫到过别的二维码最优先；扫了很久没认到就提示粘贴 */
    fun hint(elapsedMs: Long, foreignSeenAtMs: Long?, nowMs: Long): Hint = when {
        foreignSeenAtMs != null && nowMs - foreignSeenAtMs < 4_000L -> Hint.Foreign
        elapsedMs >= PASTE_HINT_AFTER_MS -> Hint.Paste
        else -> Hint.None
    }

    /** 打开扫码页时相机怎么走：已授权直接扫；没授权且还能弹系统框就去申请；被拒后给「去设置」+ 拍照识别 + 粘贴；没有相机直接粘贴 */
    enum class Entry { Scan, AskPermission, Denied, NoCamera }

    fun entry(hasCamera: Boolean, granted: Boolean, asked: Boolean): Entry = when {
        !hasCamera -> Entry.NoCamera
        granted -> Entry.Scan
        !asked -> Entry.AskPermission
        else -> Entry.Denied
    }
}

object PreviewMath {
    /** 画面（传感器已转正）宽高 → 预览铺满 vw×vh 取景框（居中裁掉多出的一边）要对 TextureView 做的缩放。TextureView 默认把缓冲拉伸成视图大小，所以要把拉伸还原再按「铺满」放大：返回 (sx, sy) */
    fun fill(contentW: Float, contentH: Float, vw: Float, vh: Float): FloatArray {
        if (contentW <= 0 || contentH <= 0 || vw <= 0 || vh <= 0) return floatArrayOf(1f, 1f)
        val ac = contentW / contentH; val av = vw / vh
        return if (av < ac) floatArrayOf(ac / av, 1f) else floatArrayOf(1f, av / ac)
    }

    /** 缓冲（宽 pw × 高 ph，传感器朝向）在 [relRotation] 度（传感器朝向 − 屏幕旋转）下转正后的宽高 */
    fun upright(pw: Int, ph: Int, relRotation: Int): IntArray = if ((relRotation % 180 + 180) % 180 == 0) intArrayOf(pw, ph) else intArrayOf(ph, pw)

    /** 把预览摆正并铺满 vw×vh 取景框要对 TextureView 做的变换：返回 (sx, sy, 顺时针旋转角, 横向放大倍数, 纵向放大倍数)，先绕中心缩放 (sx, sy) 再绕中心旋转。
     *  TextureView 画出来的是「手机按自然方向拿着时已经转正」的画面拉伸到视图大小，不管屏幕现在转没转：
     *  屏幕没转（或倒转 180°）只需还原拉伸再铺满；屏幕横过来（[displayDeg] 90 / 270）还要把画面反着转回去，这时缩放是在旋转之前做的，横竖两个方向要对调着算。
     *  后两个数是画面在屏幕上横、纵各放大了多少（≥1，多出的部分被裁掉），点按对焦用它把视图里的点还原成画面里的点。 */
    fun transform(pw: Int, ph: Int, sensor: Int, displayDeg: Int, vw: Float, vh: Float): FloatArray {
        val up = upright(pw, ph, sensor)
        val d = ((displayDeg % 360) + 360) % 360
        if (vw <= 0 || vh <= 0) return floatArrayOf(1f, 1f, 0f, 1f, 1f)
        if (d % 180 == 0) { val f = fill(up[0].toFloat(), up[1].toFloat(), vw, vh); return floatArrayOf(f[0], f[1], d.toFloat(), f[0], f[1]) }
        val f = fill(up[1].toFloat(), up[0].toFloat(), vw, vh)   // 转过来之后画面的宽高对调
        return floatArrayOf(f[1] * vh / vw, f[0] * vw / vh, (360 - d).toFloat(), f[0], f[1])
    }
}

object FocusMath {
    /** 取景框里的点 (u, v)（0..1，左上为原点，已转正）→ 传感器活动区域像素坐标；[relRotation] = 传感器朝向 − 屏幕旋转（0/90/180/270） */
    fun toSensor(u: Float, v: Float, relRotation: Int, activeW: Int, activeH: Int): IntArray {
        val (x, y) = when (((relRotation % 360) + 360) % 360) {
            90 -> v to (1f - u)
            180 -> (1f - u) to (1f - v)
            270 -> (1f - v) to u
            else -> u to v
        }
        return intArrayOf((x.coerceIn(0f, 1f) * (activeW - 1)).toInt(), (y.coerceIn(0f, 1f) * (activeH - 1)).toInt())
    }
}

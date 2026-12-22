// 扫码加入（实时取景连续识别）的纯逻辑：逐帧认码、认到的内容分类、提示时机、相机权限入口、预览缩放与点按对焦换算。
// 用户原话「拍二维码一直识别不上，能不能改成自动识别」：以前是调系统相机拍一张再解（照片还会被缩到 ~1000px），认不出只提示再拍；现在是连续帧。
package dev.yoli.pam.ui

import com.google.zxing.BarcodeFormat
import com.google.zxing.EncodeHintType
import com.google.zxing.qrcode.QRCodeWriter
import com.google.zxing.PlanarYUVLuminanceSource
import com.google.zxing.qrcode.decoder.ErrorCorrectionLevel
import dev.yoli.pam.net.JoinLink
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.util.Base64

class QrFrameTest {
    /** 和真实加入链接同形态的假链接（不含真令牌）：v/t/r(4 条)/k(32 字节公钥)/h；约 490 字符 */
    private fun fakeLink(roster: Int = 4): String {
        fun b64(b: ByteArray) = Base64.getUrlEncoder().withoutPadding().encodeToString(b)
        val urls = listOf("http://192.168.199.118:18810" to "lan", "http://100.64.0.7:18810" to "tailscale", "https://familiar.example.test" to "public", "https://familiar.203-0-113-9.sslip.io:8443" to "public")
            .take(roster).joinToString(",") { """{"url":"${it.first}","kind":"${it.second}"}""" }
        val json = """{"v":1,"t":"ppt_${"x".repeat(32)}","r":[$urls],"k":"${b64(ByteArray(32) { (it * 7).toByte() })}","h":"0123456789abcdef"}"""
        return JoinLink.prefix() + b64(json.toByteArray())
    }

    /** 把二维码画进 w×h 的亮度平面：模块 [mod] 像素，左上角 (ox, oy)，背景灰；[invert] = 白码黑底；行距 [stride] */
    private fun frame(text: String, w: Int, h: Int, mod: Int, ox: Int, oy: Int, invert: Boolean = false, stride: Int = w, ecc: ErrorCorrectionLevel = ErrorCorrectionLevel.M): ByteArray {
        val m = QRCodeWriter().encode(text, BarcodeFormat.QR_CODE, 0, 0, mapOf(EncodeHintType.MARGIN to 4, EncodeHintType.ERROR_CORRECTION to ecc))
        val data = ByteArray(stride * h) { 128.toByte() }
        for (y in 0 until m.height * mod) for (x in 0 until m.width * mod) {
            val px = ox + x; val py = oy + y
            if (px !in 0 until w || py !in 0 until h) continue
            val dark = m.get(x / mod, y / mod)
            data[py * stride + px] = (if (dark != invert) 20 else 235).toByte()
        }
        return data
    }

    private fun scan(data: ByteArray, stride: Int, w: Int, h: Int): String? =
        (0 until QrFrame.REGIONS).firstNotNullOfOrNull { QrFrame.decode(data, stride, w, h, it) }

    @Test fun centeredLongJoinLinkIsFoundInLiveFrame() {
        val link = fakeLink(); assertTrue(link.length in 450..520)
        val w = 1280; val h = 720
        // 二维码约 93 模块，3 像素一格 ≈ 280px：手机离屏幕 20 厘米拍到的典型大小
        val side = 93 * 3
        val data = frame(link, w, h, 3, (w - side) / 2, (h - side) / 2)
        assertEquals(link, scan(data, w, w, h))
    }

    @Test fun codeFarFromCenterIsFoundByTheFullFramePass() {
        val link = fakeLink(); val w = 1280; val h = 720
        val data = frame(link, w, h, 3, 20, 30) // 偏到角落：中央取景区看不全，整帧那一遍认得到
        assertNull("中央取景区不应该就能认出", QrFrame.decode(data, w, w, h, 0))
        assertEquals(link, QrFrame.decode(data, w, w, h, 1))
        assertEquals(link, scan(data, w, w, h))
    }

    @Test fun invertedCodeIsFound() {
        val link = fakeLink(); val w = 1280; val h = 720
        assertEquals(link, scan(frame(link, w, h, 4, 300, 100, invert = true), w, w, h))
    }

    @Test fun rowStrideLargerThanWidthIsRespected() {
        // Camera2 的 Y 平面 rowStride 经常大于宽度（对齐到 16/64）：按 stride 取行，不按宽度
        val link = fakeLink(); val w = 1280; val h = 720; val stride = 1344
        assertEquals(link, scan(frame(link, w, h, 3, 400, 200, stride = stride), stride, w, h))
    }

    @Test fun frameWithoutCodeReturnsNullAndNeverThrows() {
        val w = 640; val h = 480
        assertNull(scan(ByteArray(w * h) { 128.toByte() }, w, w, h))
        assertNull(QrFrame.decode(ByteArray(10), w, w, h, 0)) // 数据比声明的小：返回 null，不抛
    }

    @Test fun regionsAreCenteredFinderThenFullFrame() {
        val c = QrFrame.region(0, 1280, 720)
        assertEquals((720 * QrFrame.FINDER_RATIO).toInt(), c[2]); assertEquals(c[2], c[3])
        assertEquals((1280 - c[2]) / 2, c[0]); assertEquals((720 - c[3]) / 2, c[1])
        assertEquals(listOf(0, 0, 1280, 720), QrFrame.region(1, 1280, 720).toList())
        assertEquals(QrFrame.region(0, 1280, 720).toList(), QrFrame.region(2, 1280, 720).toList()) // 轮流
    }

    @Test fun classifyJoinLinkVsOtherCodes() {
        val link = fakeLink()
        assertEquals(ScanPolicy.Hit.Join(link), ScanPolicy.classify(link))
        assertEquals(ScanPolicy.Hit.Join(link), ScanPolicy.classify("扫这个：$link 谢谢")) // 夹在文字里也认
        assertEquals(ScanPolicy.Hit.Foreign, ScanPolicy.classify("https://example.com/shop?id=1"))
        assertEquals(ScanPolicy.Hit.Foreign, ScanPolicy.classify(link.dropLast(40))) // 残缺链接不当成功，继续扫
        // 同族 / 历史 scheme 的码：粘贴能过，扫码也必须能过（P0-2：以前这里按本档 scheme 严格判定，同一个码两个结论）
        val family = link.replaceFirst("familiar://", "familiar-gov://")
        assertEquals(ScanPolicy.Hit.Join(family), ScanPolicy.classify(family))
        assertEquals(family, joinLinkIn(family))   // 首屏「粘贴」那条路给的是同一整条链接
        assertEquals(ScanPolicy.Hit.Foreign, ScanPolicy.classify(null))
        // 算力链接（朋友分享的那份）：手机端不兑换、不暂存，扫码只会提示回电脑上打开
        assertEquals(ScanPolicy.Hit.Compute, ScanPolicy.classify("https://familiar.yoliyoli.uk/s#FAMILIAR-AB12-CD34-EF56-GH78"))
        assertEquals(ScanPolicy.Hit.Compute, ScanPolicy.classify("familiar://share?code=FAMILIAR-AB12-CD34-EF56-GH78"))
    }

    @Test fun hintsFollowElapsedTimeAndForeignCodes() {
        assertEquals(ScanPolicy.Hint.None, ScanPolicy.hint(3_000, null, 3_000))
        assertEquals(ScanPolicy.Hint.Paste, ScanPolicy.hint(ScanPolicy.PASTE_HINT_AFTER_MS, null, 20_000))
        assertEquals(ScanPolicy.Hint.Foreign, ScanPolicy.hint(5_000, 4_000, 5_000))   // 刚扫到别的码：优先说「不是 Familiar 的码」
        assertEquals(ScanPolicy.Hint.Paste, ScanPolicy.hint(30_000, 4_000, 30_000))    // 很久以前扫到过：回到「粘贴」
    }

    @Test fun cameraPermissionEntryStates() {
        assertEquals(ScanPolicy.Entry.NoCamera, ScanPolicy.entry(hasCamera = false, granted = false, asked = false))
        assertEquals(ScanPolicy.Entry.Scan, ScanPolicy.entry(true, granted = true, asked = false))
        assertEquals(ScanPolicy.Entry.AskPermission, ScanPolicy.entry(true, granted = false, asked = false))
        assertEquals(ScanPolicy.Entry.Denied, ScanPolicy.entry(true, granted = false, asked = true))
        assertEquals(ScanPolicy.Entry.Scan, ScanPolicy.entry(true, granted = true, asked = true)) // 去系统设置打开后回来
    }

    @Test fun previewFillUndoesStretchAndCrops() {
        // 竖屏 1080×2400 取景框，画面转正后 720×1280（9:16）：视图更窄长 → 只需横向放大（裁掉两侧）
        val s = PreviewMath.fill(720f, 1280f, 1080f, 2400f)
        assertEquals(1.25f, s[0], 1e-4f); assertEquals(1f, s[1], 1e-4f)
        // 视图比画面更宽：只需纵向放大
        val wide = PreviewMath.fill(720f, 1280f, 1200f, 1200f)
        assertEquals(1f, wide[0], 1e-4f); assertEquals(1280f / 720f, wide[1], 1e-4f)
        // 比例一致：不缩放
        val same = PreviewMath.fill(720f, 1280f, 360f, 640f)
        assertEquals(1f, same[0], 1e-4f); assertEquals(1f, same[1], 1e-4f)
        assertEquals(listOf(1080, 1920), PreviewMath.upright(1920, 1080, 90).toList())
        assertEquals(listOf(1920, 1080), PreviewMath.upright(1920, 1080, 0).toList())
    }

    @Test fun tapToFocusMapsToSensorCoordinates() {
        // 传感器朝向 90（后置竖屏）：视图左上角 (0,0) 对应传感器的右上角，右下角 (1,1) 对应左下角
        val tl = FocusMath.toSensor(0f, 0f, 90, 4000, 3000); assertEquals(0, tl[0]); assertEquals(2999, tl[1])
        val br = FocusMath.toSensor(1f, 1f, 90, 4000, 3000); assertEquals(3999, br[0]); assertEquals(0, br[1])
        val c = FocusMath.toSensor(0.5f, 0.5f, 0, 4000, 3000); assertEquals(1999, c[0]); assertEquals(1499, c[1])
        val out = FocusMath.toSensor(2f, -1f, 270, 4000, 3000); assertTrue(out[0] in 0..3999 && out[1] in 0..2999)
    }

    // ── 回归守卫：主路径必须是实时预览流，不能退回「调系统相机拍一张」；清单要声明相机权限（且非必需硬件） ──
    private fun src(rel: String) = (File("src/main/$rel").takeIf { it.exists() } ?: File("app/src/main/$rel")).readText()

    @Test fun joinDialogPrimaryPathIsLiveScanNotTakePicture() {
        val s = src("java/dev/yoli/pam/ui/JoinScan.kt")
        val dialog = s.substring(s.indexOf("fun JoinDialog"), s.indexOf("private fun JoinFallback"))
        assertTrue("JoinDialog 应走 ScanSheet 实时取景", "ScanSheet(" in dialog)
        assertTrue("取景页里没有 QrCamera", "QrCamera(" in s)
        assertTrue("主路径不能再用系统相机拍照", "TakePicture" !in dialog && "IMAGE_CAPTURE" !in dialog)
    }

    @Test fun manifestDeclaresCameraButNotRequired() {
        val m = src("AndroidManifest.xml")
        assertTrue("android.permission.CAMERA" in m)
        assertTrue(Regex("""uses-feature\s+android:name="android.hardware.camera"\s+android:required="false"""").containsMatchIn(m))
    }

    @Test fun photoFallbackKeepsResolutionForLongJoinLinks() {
        // 4000×3000 的照片以前被缩成 1000px 长边（二维码一格不到 3 像素）；现在原尺寸认
        assertEquals(1, PhotoDecode.sampleFor(4000, 3000))
        assertEquals(1, PhotoDecode.sampleFor(4160, 3120))
        assertEquals(2, PhotoDecode.sampleFor(8000, 6000))
        assertEquals(4, PhotoDecode.sampleFor(12000, 9000))
        assertTrue((1..16384 step 97).all { PhotoDecode.sampleFor(it, it / 2 + 1) * PhotoDecode.MAX_LONG_EDGE >= it })
    }

    // ── 相册选图 / 双二值化（P0：扫码内嵌相册 + 识码率加固） ──

    /** 亮度平面 → 灰度 ARGB 像素（模拟 Bitmap.getPixels 的返回值） */
    private fun rgbOf(luma: ByteArray, w: Int, h: Int): IntArray = IntArray(w * h) {
        val v = luma[it].toInt() and 255
        (0xFF shl 24) or (v shl 16) or (v shl 8) or v
    }

    @Test fun albumRgbDecodesScreenshotLikeImage() {
        val link = fakeLink(); val w = 1280; val h = 720
        val side = 93 * 3
        val luma = frame(link, w, h, 3, (w - side) / 2, (h - side) / 2)
        // 相册里的一张截图：和相机帧同样的内容，只是以 ARGB 像素交给解码器（decodeRgb 走的是同一条二值化链）
        assertEquals(link, QrFrame.decodeRgb(rgbOf(luma, w, h), w, h))
        // 带颜色的底（浅蓝）也认：亮度加权后仍是「深码浅底」
        val blue = IntArray(w * h) { i ->
            val v = luma[i].toInt() and 255
            if (v > 200) (0xFF shl 24) or (100 shl 16) or (150 shl 8) or 255 else (0xFF shl 24) or (20 shl 16) or (20 shl 8) or 20
        }
        assertEquals(link, QrFrame.decodeRgb(blue, w, h))
    }

    @Test fun albumRgbRejectsShortBuffer() {
        assertNull(QrFrame.decodeRgb(IntArray(10), 100, 100))   // 像素不够：返回 null，不越界读
        assertNull(QrFrame.decodeRgb(IntArray(100), 0, 100))
    }

    @Test fun globalHistogramPassIsInTheChainAndDecodes() {
        // 两档二值化各跑一遍：0 Hybrid 原图、1 Hybrid 反色、2 Global 原图、3 Global 反色。
        // 不靠「某张图恰好只有 Global 认得出」那种不稳定样本，而是分别证明两档都接在链路里、都能解出干净码。
        val link = fakeLink(); val w = 1280; val h = 720; val side = 93 * 3
        val normal = PlanarYUVLuminanceSource(frame(link, w, h, 3, (w - side) / 2, (h - side) / 2), w, h, 0, 0, w, h, false)
        assertEquals(link, QrFrame.decodePass(normal, 0))
        assertEquals(link, QrFrame.decodePass(normal, 2))
        // 反色码：Hybrid 原图认不出，第 1 档（反色）才行；Global 的档位同样按「原图、反色」成对存在
        val inv = PlanarYUVLuminanceSource(frame(link, w, h, 3, (w - side) / 2, (h - side) / 2, invert = true), w, h, 0, 0, w, h, false)
        assertNull(QrFrame.decodePass(inv, 0))
        assertEquals(link, QrFrame.decodePass(inv, 1))
        assertEquals(link, QrFrame.decodePass(inv, 3))
        assertNull(QrFrame.decodePass(normal, QrFrame.PASSES))   // 超出档位：null，不抛
        // 整链（decodeSource）对反色码的结论不变（老路径优先，兜底不改变结果）
        assertEquals(link, scan(frame(link, w, h, 3, (w - side) / 2, (h - side) / 2, invert = true), w, w, h))
    }

    @Test fun albumDecodeShrinksTo1600LongEdge() {
        assertEquals(1, AlbumDecode.sampleFor(1600, 1200))
        assertEquals(2, AlbumDecode.sampleFor(1601, 900))
        assertEquals(2, AlbumDecode.sampleFor(3000, 2000))
        assertEquals(4, AlbumDecode.sampleFor(6000, 4000))
        assertEquals(16, AlbumDecode.sampleFor(16384, 16384))
        // 缩完长边一定 ≤1600（不 OOM），且不会缩过头（每边至少还有 1600/2 = 800）
        assertTrue((1000..20000 step 311).all {
            val s = AlbumDecode.sampleFor(it, it / 2 + 1)
            it / s <= AlbumDecode.MAX_LONG_EDGE && it / (s / 2).coerceAtLeast(1) > AlbumDecode.MAX_LONG_EDGE / 2
        })
    }

    @Test fun scanSheetBottomBarHasAlbumTorchPasteCancel() {
        // 静态守卫：相册只能在扫码页里（不进一级菜单）；底部就是 [相册][手电筒][粘贴链接][取消] 四键
        val s = File("src/main/java/dev/yoli/pam/ui/JoinScan.kt").takeIf { it.exists() } ?: File("app/src/main/java/dev/yoli/pam/ui/JoinScan.kt")
        val src = s.readText()
        val sheet = src.substring(src.indexOf("private fun ScanSheet"), src.indexOf("private fun JoinFallback"))
        assertTrue("扫码页底部应有相册", "R.string.join_album" in sheet)
        assertTrue("相册用系统照片选择器（零存储权限）", "PickVisualMedia" in src && "ImageOnly" in src)
        assertTrue("手电筒仍在（有闪光灯时）", "join_torch_on" in sheet)
        assertTrue("粘贴链接仍在", "join_paste" in sheet)
        assertTrue("取消仍在", "R.string.cancel" in sheet)
        // 选图解码：长边 ≤1600 的后台解码 + 同一套分类
        assertTrue("相册解码走 decodeQrUri", "decodeQrUri" in src)
        assertTrue("相册也走同一个 ScanPolicy.classify", "ScanPolicy.classify(text)" in src)
        // 退路页同样有「从相册选二维码」
        val fallback = src.substring(src.indexOf("private fun JoinFallback"))
        assertTrue("退路页有从相册选二维码", "R.string.join_album_pick" in fallback)
    }
}

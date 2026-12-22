// 节点树读不出字的那一屏，截图在本机识字补上（docs/design/screen-msg.md）：无障碍截屏（Android 11+ 的 AccessibilityService.takeScreenshot，
// 和手机任务同一个入口）不闪屏、不出声、不弹授权框；Android 10 及以下没有这个接口，不截。图只在内存里：裁到列表那块、缩到宽 720、
// 随包的 ML Kit 中文识别（和读图同一套，ImageReader）读成一行行文字和位置，图当场回收，不存、不传。安全窗口（FLAG_SECURE）截不到就记下这个包，之后不再截。
package dev.yoli.pam.hands.observe

import android.content.Context
import android.graphics.Bitmap
import android.os.Build
import com.google.mlkit.vision.common.InputImage
import com.google.mlkit.vision.text.Text
import com.google.mlkit.vision.text.TextRecognition
import com.google.mlkit.vision.text.chinese.ChineseTextRecognizerOptions
import dev.yoli.pam.accessibility.PamAccessibilityService
import dev.yoli.pam.hands.mika.ScreenReader
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlin.coroutines.resume

object ScreenOcr {
    private const val WIDTH = 720
    private const val SECURE_WINDOW = 5 // AccessibilityService.ERROR_TAKE_SCREENSHOT_SECURE_WINDOW

    /** 截不了、安全窗口、识别出错返回 null。 */
    suspend fun read(ctx: Context, svc: PamAccessibilityService, area: ObsBox, pkg: String): List<Pair<String, ObsBox>>? {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) return null
        val shot = svc.captureScreenshot()
        val full = shot.bitmap ?: run {
            if (shot.errorMessage?.endsWith("code=$SECURE_WINDOW") == true) ObserveRules.markSecure(pkg)
            return null
        }
        // 读树和截图之间他切走了（可能切到了不读的界面）：这张不用
        if (ScreenReader.topPackage(svc.windows ?: emptyList()) != pkg) { full.recycle(); return null }
        val l = area.l.coerceIn(0, full.width - 1)
        val t = area.t.coerceIn(0, full.height - 1)
        val w = (area.r.coerceAtMost(full.width) - l).coerceAtLeast(1)
        val h = (area.b.coerceAtMost(full.height) - t).coerceAtLeast(1)
        val scale = minOf(1f, WIDTH.toFloat() / w)
        // 裁的是整张、缩放比例为 1 时 createBitmap / createScaledBitmap 会把原图原样返回：只回收不再用的那张
        val small = try {
            val crop = Bitmap.createBitmap(full, l, t, w, h)
            if (scale < 1f) Bitmap.createScaledBitmap(crop, (w * scale).toInt().coerceAtLeast(1), (h * scale).toInt().coerceAtLeast(1), true)
                .also { if (it !== crop) crop.recycle() }
            else crop
        } catch (e: Exception) {
            full.recycle()
            return null
        }
        if (small !== full) full.recycle()
        dev.yoli.pam.node.ensureMlKit(ctx)
        val client = TextRecognition.getClient(ChineseTextRecognizerOptions.Builder().build())
        return try {
            val text = suspendCancellableCoroutine<Text?> { k ->
                client.process(InputImage.fromBitmap(small, 0)).addOnCompleteListener { done -> if (k.isActive) k.resume(if (done.isSuccessful) done.result else null) }
            } ?: return null
            text.textBlocks.flatMap { it.lines }.mapNotNull { line ->
                val r = line.boundingBox ?: return@mapNotNull null
                line.text to ObsBox(l + (r.left / scale).toInt(), t + (r.top / scale).toInt(), l + (r.right / scale).toInt(), t + (r.bottom / scale).toInt())
            }
        } finally {
            runCatching { client.close() }
            small.recycle()
        }
    }
}

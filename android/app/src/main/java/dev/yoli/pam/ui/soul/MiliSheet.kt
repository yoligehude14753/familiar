// Android 和 Web 共用 web/public/mili 图集，Gradle 同步到 assets/mili。
// 只解码当前动作，按头像实际像素降采样。缓存也供衣橱色样使用。
// 运动时钟只跟动作和播放规则走，换装或切到后台再返回都保留帧序号。
package dev.yoli.pam.ui.soul

import android.graphics.BitmapFactory
import android.util.LruCache
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.drawscope.scale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import java.io.IOException
import kotlin.math.roundToInt
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.withContext

private val images = object : LruCache<String, ImageBitmap>(12 * 1024 * 1024) {
    override fun sizeOf(key: String, value: ImageBitmap) = value.width * value.height * 4
}

@Composable
internal fun miliImage(path: String, sample: Int = 1): ImageBitmap? {
    val assets = LocalContext.current.assets
    val key = "$sample/$path"
    // 切换时保留上一张，等新图解码好了再替换，避免中间闪一下图标。
    val image by produceState(images.get(key), assets, key) {
        value = images.get(key) ?: withContext(Dispatchers.IO) {
            try {
                val options = BitmapFactory.Options().apply { inSampleSize = sample }
                assets.open(path).use { BitmapFactory.decodeStream(it, null, options) }
                    ?.asImageBitmap()?.also { images.put(key, it) }
            } catch (_: IOException) { null }
        }
    }
    return image
}

@Composable
internal fun MiliSheet(sizeDp: Int, outfit: String, motion: SoulMotion, compact: Boolean, tier: Tier, visible: Boolean) {
    val px = with(LocalDensity.current) { sizeDp.dp.toPx() }
    val sample = when { px <= 84 -> 4; px <= 168 -> 2; else -> 1 }
    val sheet = if (sizeDp >= 24) miliImage(motion.sheet(outfit), sample) else null
    if (sheet == null || sheet.width % 5 != 0) {
        Image(painterResource(R.drawable.mili_icon), null, Modifier.fillMaxSize().clip(CircleShape))
        return
    }
    val animate = motion.animates(tier)
    var cursor by remember(motion) { mutableIntStateOf(0) }
    LaunchedEffect(motion, animate, visible) {
        if (animate && visible) while (isActive) {
            delay(motion.delayAt(cursor))
            cursor = (cursor + 1) % motion.frames.size
        }
    }
    val crop = if (compact) Modifier.clip(CircleShape).background(Color(0xFFFFF2D6)) else Modifier
    Canvas(Modifier.fillMaxSize().then(crop)) {
        val frame = if (animate) motion.frames[cursor] else motion.still
        val width = sheet.width / 5
        val height = if (compact) width else sheet.height
        val destWidth = (size.height * width / height).roundToInt()
        if (!compact) {
            val foot = Offset(center.x, size.height * .955f)
            val radius = size.width * .33f
            scale(1f, .14f, foot) {
                drawCircle(Brush.radialGradient(listOf(Color(0x38874B15), Color.Transparent), foot, radius), radius, foot)
            }
        }
        drawImage(sheet, srcOffset = IntOffset(width * frame, 0), srcSize = IntSize(width, height),
            dstOffset = IntOffset(((size.width - destWidth) / 2).roundToInt(), 0),
            dstSize = IntSize(destWidth, size.height.roundToInt()))
    }
}

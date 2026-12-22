// 加入链接渲染成二维码：用 zxing core 编码成布尔矩阵（纯 JVM，单测见 QrTest），界面按整数像素画在 Compose Canvas 上。
// 编码失败（空串、超长）返回 null，界面显示占位，不崩。
package dev.yoli.pam.ui

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import com.google.zxing.BarcodeFormat
import com.google.zxing.EncodeHintType
import com.google.zxing.qrcode.QRCodeWriter
import com.google.zxing.qrcode.decoder.ErrorCorrectionLevel

class QrMatrix(val size: Int, private val bits: BooleanArray) {
    operator fun get(x: Int, y: Int): Boolean = bits[y * size + x]
}

object Qr {
    /** 留白（模块数）：QR 规范最低 4。原来只有 1 模块 + 8dp 白框，深色界面里扫描库找不到码的边 */
    const val QUIET = 4
    /** 屏幕上每个模块至少 3 px：放不下就超出可用宽度，不缩小（缩小到 2 px 以下摄像头在正常距离下分不开模块） */
    const val MIN_CELL_PX = 3

    /** 每个模块几个屏幕像素：取整数（非整数缩放会把模块边缘抹糊），不小于 [MIN_CELL_PX] */
    fun cellPx(modules: Int, availPx: Int): Int = maxOf(MIN_CELL_PX, availPx / (modules + 2 * QUIET))

    /** 纯码（不含留白），纠错 M；编码失败（空串、超长）返回 null */
    fun encode(text: String?): QrMatrix? {
        if (text.isNullOrEmpty()) return null
        return runCatching {
            val hints = mapOf(EncodeHintType.MARGIN to 0, EncodeHintType.ERROR_CORRECTION to ErrorCorrectionLevel.M, EncodeHintType.CHARACTER_SET to "UTF-8")
            val m = QRCodeWriter().encode(text, BarcodeFormat.QR_CODE, 0, 0, hints)
            val n = m.width
            QrMatrix(n, BooleanArray(n * n) { m.get(it % n, it / n) })
        }.getOrNull()
    }

    /** 屏幕上实际画出来的灰度图（0 黑 / 255 白，含留白、每模块 [cell] px）：界面画的就是它，单测拿它去解码 */
    fun luminance(m: QrMatrix, cell: Int): Pair<Int, ByteArray> {
        val side = (m.size + 2 * QUIET) * cell
        val px = ByteArray(side * side) { 0xFF.toByte() }
        for (y in 0 until m.size) for (x in 0 until m.size) if (m[x, y]) {
            for (dy in 0 until cell) for (dx in 0 until cell) px[((y + QUIET) * cell + dy) * side + (x + QUIET) * cell + dx] = 0
        }
        return side to px
    }
}

/** 文本画成二维码（zxing 编码）：黑码白底（固定，不跟深色主题反色）、4 模块留白、每模块整数 px；dim = 过期（40% 透明）；text 为空时是灰底「QR」占位 */
@Composable
fun QrImage(text: String?, size: Dp, dim: Boolean = false) {
    val m = remember(text) { Qr.encode(text) }
    val alpha = if (dim) 0.4f else 1f
    if (m == null) {
        Box(Modifier.size(size).clip(RoundedCornerShape(12.dp)).background(Muse.fill).alpha(alpha), contentAlignment = Alignment.Center) { Text("QR", style = MuseType.body.copy(color = Muse.textSecondary)) }
        return
    }
    val availPx = with(LocalDensity.current) { size.roundToPx() }
    val cell = Qr.cellPx(m.size, availPx)
    val side = with(LocalDensity.current) { ((m.size + 2 * Qr.QUIET) * cell).toDp() }
    Canvas(Modifier.size(side).background(Color.White).alpha(alpha)) {
        for (y in 0 until m.size) for (x in 0 until m.size) if (m[x, y])
            drawRect(Color.Black, Offset(((x + Qr.QUIET) * cell).toFloat(), ((y + Qr.QUIET) * cell).toFloat()), Size(cell.toFloat(), cell.toFloat()))
    }
}

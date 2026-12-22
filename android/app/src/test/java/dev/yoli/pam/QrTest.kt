// 加入二维码（ui/Qr.kt）：留白 4 模块、每模块整数像素且 ≥ 3、黑码白底；界面画的那张图用 zxing 解回原文；
// 真实形状的加入链接（局域网 + 公网 + 中继各一条）不超过 QR 版本 16（81 模块）。
package dev.yoli.pam

import com.google.zxing.BinaryBitmap
import com.google.zxing.LuminanceSource
import com.google.zxing.common.HybridBinarizer
import com.google.zxing.qrcode.QRCodeReader
import dev.yoli.pam.ui.Qr
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.Base64

class QrTest {
    private fun link(urls: List<Pair<String, String>>): String {
        val pub = "A".repeat(43)
        val r = urls.joinToString(",") { """{"url":"${it.first}","kind":"${it.second}"}""" }
        val json = """{"v":1,"t":"ppt_${"A".repeat(32)}","r":[$r],"k":"$pub","h":"abcdefghijklmnop"}"""
        return "familiar://join#" + Base64.getUrlEncoder().withoutPadding().encodeToString(json.toByteArray())
    }
    private val three = listOf("http://192.168.199.118:18810" to "lan", "https://familiar.yoliyoli.uk" to "public", "https://relay.yoliyoli.uk/h/abcdefghijklmnop" to "relay")

    private class Lum(val w: Int, val px: ByteArray) : LuminanceSource(w, w) {
        override fun getRow(y: Int, row: ByteArray?): ByteArray { val r = row ?: ByteArray(w); System.arraycopy(px, y * w, r, 0, w); return r }
        override fun getMatrix(): ByteArray = px
    }

    @Test fun cellIsWholePixelsAndAtLeastThree() {
        for (avail in listOf(300, 480, 800, 1000)) {
            val c = Qr.cellPx(81, avail)
            assertTrue("cell=$c", c >= Qr.MIN_CELL_PX)
            if (avail >= (81 + 2 * Qr.QUIET) * Qr.MIN_CELL_PX) assertTrue(c * (81 + 2 * Qr.QUIET) <= avail)
        }
    }

    @Test fun quietZoneIsAtLeastFourModules() = assertTrue(Qr.QUIET >= 4)

    @Test fun drawnImageIsBlackOnWhiteWithQuietZoneAndDecodesBack() {
        val text = link(three)
        val m = assertNotNull(Qr.encode(text)).let { Qr.encode(text)!! }
        val cell = Qr.cellPx(m.size, 900)
        val (side, px) = Qr.luminance(m, cell)
        // 四周留白全白
        for (i in 0 until Qr.QUIET * cell) for (j in 0 until side) { assertEquals(-1, px[i * side + j].toInt()); assertEquals(-1, px[j * side + i].toInt()) }
        val r = QRCodeReader().decode(BinaryBitmap(HybridBinarizer(Lum(side, px))))
        assertEquals(text, r.text)
    }

    @Test fun realisticJoinLinkFitsVersion16() {
        assertTrue("modules=${Qr.encode(link(three))!!.size}", Qr.encode(link(three))!!.size <= 81)
    }

    @Test fun emptyTextHasNoMatrix() { assertEquals(null, Qr.encode("")); assertEquals(null, Qr.encode(null)) }
}

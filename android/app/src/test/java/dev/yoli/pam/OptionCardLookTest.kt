package dev.yoli.pam

import androidx.compose.ui.graphics.Color
import dev.yoli.pam.ui.Muse
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.pow

/** 选项与正文有视觉区分，文字在按钮、聊天气泡与米色背景上保持可读。 */
class OptionCardLookTest {
    private fun over(top: Color, bottom: Color): Color {
        val a = top.alpha
        return Color(top.red * a + bottom.red * (1 - a), top.green * a + bottom.green * (1 - a), top.blue * a + bottom.blue * (1 - a))
    }
    private fun lum(c: Color): Double {
        fun f(x: Float) = x.toDouble().let { if (it <= 0.03928) it / 12.92 else ((it + 0.055) / 1.055).pow(2.4) }
        return 0.2126 * f(c.red) + 0.7152 * f(c.green) + 0.0722 * f(c.blue)
    }
    private fun contrast(a: Color, b: Color): Double { val x = lum(a); val y = lum(b); return (maxOf(x, y) + 0.05) / (minOf(x, y) + 0.05) }
    private fun dist(a: Color, b: Color) = kotlin.math.abs(a.red - b.red) + kotlin.math.abs(a.green - b.green) + kotlin.math.abs(a.blue - b.blue)

    @Test fun choicesAndChatRetainContrast() {
        val fill = over(Muse.accentTint, Muse.bg)
        assertTrue("选项底色和助手卡片太像", dist(fill, Muse.agentBubble) > 0.04f)
        assertTrue("选项描边不可见", Muse.accentBorder.alpha > 0.1f)
        for ((ink, bg) in listOf(
            Muse.text to fill, Muse.textSecondary to fill, Muse.link to Muse.accentSoft,
            Muse.onAccent to Muse.primary, Muse.onAccent to Muse.brand, Muse.textTertiary to Muse.bg,
            Muse.userText to Muse.userBubble, Muse.userLink to Muse.userBubble,
        )) {
            assertTrue("$ink 在 $bg 上的对比度为 ${contrast(ink, bg)}", contrast(ink, bg) >= 4.5)
        }
    }
}

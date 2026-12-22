package dev.yoli.pam.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class ImeTimerTest {
    private val lines = mutableListOf<String>()
    private val t = ImeTimer { lines += it }

    @Test fun logsDelayToFirstFrameAndToFullyShown() {
        t.focused(1_000, 0)
        t.inset(1_010, 0, 800)
        t.inset(1_300, 100, 800)
        t.inset(1_500, 500, 800)
        t.inset(1_700, 800, 800)
        assertEquals(listOf("输入法：点输入框到开始弹出 300 ms，到弹好 700 ms，动画 3 帧"), lines)
        t.inset(1_800, 790, 800) // 弹好之后的变化不再记
        assertEquals(1, lines.size)
    }

    @Test fun keyboardAlreadyUpOrUnfocusedOrNeverShownIsNotLogged() {
        t.focused(0, 600)
        t.inset(10, 800, 800)
        t.focused(100, 0); t.unfocused()
        t.inset(200, 800, 800)
        t.focused(1_000, 0)
        t.inset(1_000 + ImeTimer.GIVE_UP_MS + 1, 800, 800) // 实体键盘：一直没弹，过了上限才来的变化不算
        assertTrue(lines.isEmpty())
    }
}

package dev.yoli.pam

import dev.yoli.pam.ui.MemClaim
import dev.yoli.pam.ui.claimLine
import org.junit.Assert.assertEquals
import org.junit.Test

// 记忆页条目下面那一行：来源 · 日期 · 到期（0.3.9.8：从观察整理出的条目带「来自 短信 / 浏览记录 / 文件」）
class MemoryClaimLineTest {
    @Test fun sourceComesFirstAndBlanksTakeNoRoom() {
        assertEquals("来自短信 · 11月10日 · 到 11月24日", claimLine("来自短信", "11月10日", "到 11月24日"))
        assertEquals("11月10日", claimLine(null, "11月10日", null))
        assertEquals("来自通话记录", claimLine("来自通话记录", "", null))
        assertEquals("", claimLine("", "", ""))
    }

    @Test fun oldCoreWithoutFromStillParses() {
        assertEquals("", MemClaim("c1", "fact", "他在北京", "", null, null).from)
    }
}

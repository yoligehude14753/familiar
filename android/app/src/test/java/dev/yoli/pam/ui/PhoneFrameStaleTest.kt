// 手机任务卡小画面角标（ui/PhoneCardLogic.kt PhoneCards.frameStale）：手上的帧落后 Core 最新帧很久时不能写「实时」。
package dev.yoli.pam.ui

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class PhoneFrameStaleTest {
    private fun card(frameTs: Long) = PhoneCardInfo(runId = "r1", title = "t", frameTs = frameTs)

    @Test fun frameMuchOlderThanCoresNewestIsStale() {
        assertTrue(PhoneCards.frameStale(card(100_000), 100_000 - PhoneCards.FRAME_STALE_MS - 1))
    }

    @Test fun freshOrJustFetchingOrNoFrameIsNotStale() {
        assertFalse(PhoneCards.frameStale(card(100_000), 100_000))                       // 已是最新
        assertFalse(PhoneCards.frameStale(card(100_000), 100_000 - PhoneCards.FRAME_STALE_MS)) // 取图在途的正常间隔
        assertFalse(PhoneCards.frameStale(card(100_000), 0))                              // 还没取到帧：画的是占位，不写角标
    }
}

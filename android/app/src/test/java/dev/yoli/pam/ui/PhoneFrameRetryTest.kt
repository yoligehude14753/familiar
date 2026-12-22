// 手机任务卡取画面失败后的重试节奏（ui/PhoneCardLogic.kt PhoneCards.frameRetryDelayMs）。
package dev.yoli.pam.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Test

class PhoneFrameRetryTest {
    @Test fun firstFailuresRetryWithGrowingDelay() {
        assertEquals(listOf(2_000L, 4_000L, 8_000L), (0..2).map { PhoneCards.frameRetryDelayMs(it) })
    }

    @Test fun givesUpAfterThreeFailuresSoItCannotSpinForever() {
        assertNull(PhoneCards.frameRetryDelayMs(3)); assertNull(PhoneCards.frameRetryDelayMs(99))
        assertNotNull(PhoneCards.frameRetryDelayMs(0))
    }
}

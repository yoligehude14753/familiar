// 通知回复转交加急 Worker 时的体积门：WorkManager 的 Data 超 10 KB 会在 build() 抛异常。
package dev.yoli.pam.service

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ActionPayloadTest {
    @Test fun normalReplyFits() {
        assertTrue(ActionPayload.fits(listOf("main", "好的，我晚点回你", "m_123", null)))
    }

    @Test fun hugePastedReplyDoesNotFit() {
        // 4000 个汉字 = 12000 字节，超过 Data 上限
        assertFalse(ActionPayload.fits(listOf("main", "字".repeat(4000))))
    }

    @Test fun sizeIsCountedInBytesAcrossAllParts() {
        assertTrue(ActionPayload.fits(listOf("a".repeat(7_990))))
        assertFalse(ActionPayload.fits(listOf("a".repeat(7_990), "b".repeat(20))))
        assertFalse(ActionPayload.fits(listOf("字".repeat(2_700)))) // 2700 字 = 8100 字节，按字数数会漏掉
    }
}

// chat.retry 失败后的去向（ChatLogic.retryResends）：只有真正旧 Core 才退回再发；delivered / not_supported 不重发。
package dev.yoli.pam.ui

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class RetryFallbackTest {
    @Test fun onlyOldCoreFallsBackToResend() {
        assertTrue(ChatLogic.retryResends("unknown_method"))
        assertFalse(ChatLogic.retryResends("not_supported"))
        assertFalse(ChatLogic.retryResends("delivered"))
    }

    @Test fun everythingElseIsAFixedFailure() {
        for (c in listOf(null, "timeout", "busy", "not_found", "offline")) assertFalse(c.toString(), ChatLogic.retryResends(c))
    }
}

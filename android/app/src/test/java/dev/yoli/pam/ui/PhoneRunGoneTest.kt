// 手机任务卡的更新顺序（ui/PhoneCardLogic.kt PhoneCards.merge / withCard）：结束是终态，晚到的旧回包不能把已结束的卡翻回进行中。
package dev.yoli.pam.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class PhoneRunGoneTest {
    @Test fun coreNotFoundOnWatchMeansTheTaskEnded() {
        assertTrue(PhoneCards.runGone(dev.yoli.pam.net.RpcException("not_found", remote = true)))
    }

    @Test fun otherFailuresAreNotAnEndSignal() {
        assertFalse(PhoneCards.runGone(dev.yoli.pam.net.RpcException("not_found"))) // 本地造的（不是 Core 回的）
        assertFalse(PhoneCards.runGone(dev.yoli.pam.net.RpcException("timeout")))
        assertFalse(PhoneCards.runGone(dev.yoli.pam.net.RpcException("busy", remote = true)))
        assertFalse(PhoneCards.runGone(java.io.IOException("x")))
        assertFalse(PhoneCards.runGone(null))
    }
}

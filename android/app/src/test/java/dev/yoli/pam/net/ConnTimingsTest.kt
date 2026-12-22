// 连接时序常量与纯判断：握手上限三端统一 20 s（局域网 6 s）、重试封顶 15 s、切网 / 验证通过 / 换 IP 的触发条件。
package dev.yoli.pam.net

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ConnTimingsTest {
    @Test fun constantsAreTheAgreedValues() {
        assertEquals(20_000L, ConnTimings.HELLO_MS)
        assertEquals(6_000L, ConnTimings.HELLO_LAN_MS)
        assertEquals(1_500L, ConnTimings.RACE_DELAY_MS)
        assertEquals(15_000L, ConnTimings.BACKOFF_MAX_MS)
        assertEquals(0.25, ConnTimings.BACKOFF_JITTER, 0.0)
    }

    @Test fun helloLimitIs20sExceptLan() {
        assertEquals(20_000L, ConnTimings.helloMs("https://relay.example.com/h/abcdefghij234567"))
        assertEquals(20_000L, ConnTimings.helloMs("https://familiar.example.com"))
        assertEquals(20_000L, ConnTimings.helloMs("http://1.2.3.4:18810")) // 国内明文公网入口
        assertEquals(20_000L, ConnTimings.helloMs("http://100.100.1.2:18810")) // tailnet
        assertEquals(6_000L, ConnTimings.helloMs("http://192.168.1.5:18810"))
        assertEquals(6_000L, ConnTimings.helloMs("http://10.0.0.8:18810"))
        assertEquals(6_000L, ConnTimings.helloMs("http://127.0.0.1:18810"))
        assertEquals(20_000L, ConnTimings.helloMs(null))
    }

    @Test fun capLowersTheLimitButNeverRaisesIt() {
        assertEquals(300L, ConnTimings.helloMs("https://relay.example.com/h/abcdefghij234567", 300))
        assertEquals(6_000L, ConnTimings.helloMs("http://192.168.1.5:18810", 60_000))
    }

    @Test fun kickOnlyWhenJustValidatedAndNotConnected() {
        assertTrue(ConnTimings.kickOnValidated(prevValidated = false, validated = true, connected = false))
        assertFalse(ConnTimings.kickOnValidated(false, true, connected = true)) // 连着：不动
        assertFalse(ConnTimings.kickOnValidated(true, true, false)) // 一直是已验证：能力里别的字段变了
        assertFalse(ConnTimings.kickOnValidated(null, true, false)) // 没记录：onAvailable 管
        assertFalse(ConnTimings.kickOnValidated(false, false, false)) // 还没验证
        assertFalse(ConnTimings.kickOnValidated(true, false, false)) // 验证丢了
    }

    @Test fun addressChangeNeedsTwoNonEmptyDifferentSets() {
        assertTrue(ConnTimings.addressChanged(listOf("10.0.0.5"), listOf("10.0.0.9")))
        assertTrue(ConnTimings.addressChanged(listOf("10.0.0.5"), listOf("10.0.0.5", "192.168.1.2")))
        assertFalse(ConnTimings.addressChanged(listOf("10.0.0.5", "192.168.1.2"), listOf("192.168.1.2", "10.0.0.5"))) // 顺序不算
        assertFalse(ConnTimings.addressChanged(null, listOf("10.0.0.5")))
        assertFalse(ConnTimings.addressChanged(emptyList(), listOf("10.0.0.5")))
        assertFalse(ConnTimings.addressChanged(listOf("10.0.0.5"), emptyList())) // 断网由 onLost 管
    }
}

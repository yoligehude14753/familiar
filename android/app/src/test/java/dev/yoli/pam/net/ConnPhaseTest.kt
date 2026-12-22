// 握手分层记录：卡在哪一层、各层耗时、失败原因归层。
package dev.yoli.pam.net

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class ConnPhaseTest {
    private var t = 1_000L
    private fun phase() = ConnPhase { t }

    @Test fun layersAdvanceAndSpansAddUp() {
        val p = phase()
        t += 3; p.enter(ConnPhase.TCP)
        t += 210; p.enter(ConnPhase.TLS)
        t += 5_230
        assertEquals(ConnPhase.TLS, p.layer)
        assertEquals(5_230L, p.elapsedInLayer())
        assertEquals(mapOf("dns" to 3L, "tcp" to 210L, "tls" to 5_230L), p.spans())
        assertTrue(p.describe("timeout").startsWith("卡在 tls（已 5230 ms）：dns 3 → tcp 210 → tls 5230"))
        assertTrue(p.describe("timeout").endsWith("；timeout"))
    }

    @Test fun reenteringALayerKeepsTheFirstStart() { // 一个域名多个 IP 时 connectStart 会来多次
        val p = phase()
        t += 1; p.enter(ConnPhase.TCP)
        t += 100; p.enter(ConnPhase.TCP)
        t += 50
        assertEquals(150L, p.spans()["tcp"])
    }

    @Test fun summaryForSuccess() {
        val p = phase()
        t += 3; p.enter(ConnPhase.TCP)
        t += 20; p.enter(ConnPhase.UPGRADE)
        t += 30; p.enter(ConnPhase.NOISE)
        t += 40; p.enter(ConnPhase.HELLO)
        t += 50
        assertEquals("dns 3 → tcp 20 → upgrade 30 → noise 40 → hello 50，共 143 ms", p.summary())
        assertEquals(143L, p.spentMs())
    }

    @Test fun exceptionTellsTheLayer() {
        val p = phase()
        assertEquals(ConnPhase.DNS, p.layerOf(java.net.UnknownHostException("x")))
        assertEquals(ConnPhase.TLS, p.layerOf(javax.net.ssl.SSLException("x"))) // 还停在 dns / tcp 时 SSL 异常归 tls
        p.enter(ConnPhase.NOISE)
        assertEquals(ConnPhase.NOISE, p.layerOf(java.io.IOException("x")))
    }
}

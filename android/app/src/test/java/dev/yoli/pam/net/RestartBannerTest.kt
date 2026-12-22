package dev.yoli.pam.net

import dev.yoli.pam.proto.Frame
import dev.yoli.pam.proto.FrameCodec
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** 计划内重启（T-294）：hello_ok.restarting 与 core.restarting 的 phase 怎么变成横幅状态 */
class RestartBannerTest {
    @Test fun helloOkCarriesRestarting() {
        val on = FrameCodec.decode("""{"type":"hello_ok","core_id":"c","seq":1,"restarting":{"drained":false,"reason":"upgrade"}}""") as Frame.HelloOk
        assertTrue(on.restarting)
        val off = FrameCodec.decode("""{"type":"hello_ok","core_id":"c","seq":1}""") as Frame.HelloOk
        assertFalse(off.restarting)
    }

    @Test fun phaseMapsToBanner() {
        assertEquals(Restart.Soon, restartPhase("draining"))
        assertEquals(Restart.Soon, restartPhase("ready"))
        assertEquals(Restart.Now, restartPhase("stopping"))
        assertNull(restartPhase("cancelled"))
    }
}

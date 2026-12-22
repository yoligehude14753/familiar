// 主动卡按钮 / 「不要」共用的发法（ProactiveDiscovery.kt DiscoveryLogic.send）：线路断了 / 没等到回包补发一次，别的错不补发。
package dev.yoli.pam.ui

import dev.yoli.pam.net.RpcException
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test

class DiscoverySendTest {
    private fun row(from: RowFrom) = DiscoveryRow("k", from, "i1", "suggest", "", "", "", "go", "", "")

    @Test fun cardIsResentOnceAfterTimeoutOrDisconnect() {
        for (code in listOf("timeout", "disconnected")) {
            var calls = 0
            val v = runBlocking { DiscoveryLogic.send(row(RowFrom.CARD).copy(claimRevision = 0), primary = true) { calls++; if (calls == 1) throw RpcException(code) else "ok" } }
            assertEquals("ok", v); assertEquals(2, calls)
        }
    }

    @Test fun doneCardWithArtifactOpensFromTitle() {
        val withFile = dev.yoli.pam.proto.jsonOf("exit" to "done", "file" to dev.yoli.pam.proto.jsonOf("artifact_id" to "art_f"))
        assertEquals("art_f", DiscoveryLogic.titleOpenTarget(withFile))
        assertEquals("art_a", DiscoveryLogic.titleOpenTarget(dev.yoli.pam.proto.jsonOf("exit" to "done", "artifact_id" to "art_a")))
        assertEquals(null, DiscoveryLogic.titleOpenTarget(dev.yoli.pam.proto.jsonOf("exit" to "done")))
        assertEquals(null, DiscoveryLogic.titleOpenTarget(dev.yoli.pam.proto.jsonOf("exit" to "one_step", "artifact_id" to "art_a")))
    }

    @Test fun otherErrorsAndIdeasAreNotResent() {
        var calls = 0
        assertThrows(RpcException::class.java) { runBlocking { DiscoveryLogic.send(row(RowFrom.CARD).copy(claimRevision = 0), primary = true) { calls++; throw RpcException("not_found", remote = true) } } }
        assertEquals(1, calls)
        calls = 0
        assertThrows(RpcException::class.java) { runBlocking { DiscoveryLogic.send(row(RowFrom.IDEA), primary = true) { calls++; throw RpcException("timeout") } } }
        assertEquals(1, calls)
    }

    // 菜单项（不再提醒 / 删除）点了以后：断线 / 超时补发一次（沿用已回滚提交 bb129a6db 的 sendMuteMessage），别的错不补发
    @Test fun menuCallIsResentOnceAfterDrop() {
        for (code in listOf("timeout", "disconnected")) {
            var calls = 0
            val v = runBlocking { CardMenuLogic.send { calls++; if (calls == 1) throw RpcException(code) else "ok" } }
            assertEquals("ok", v); assertEquals(2, calls)
        }
        var calls = 0
        assertThrows(RpcException::class.java) { runBlocking { CardMenuLogic.send { calls++; throw RpcException("not_found", remote = true) } } }
        assertEquals(1, calls)
    }
}

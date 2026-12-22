// 「最近一次 hello_ok 的入口」缓存：握手成功记下、失败 / 心跳慢 / 清空（切网、IP 变）作废；Core 要重启期间的失败不算。
package dev.yoli.pam.net

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class RouteStatsLastGoodTest {
    private val a = "https://a.example.com"
    private val b = "http://192.168.1.5:18810"

    @Test fun recordedOnHandshakeOkAndNormalized() {
        val st = RouteStats()
        assertNull(st.lastGood())
        st.handshakeOk("https://a.example.com/")
        assertEquals(AuthApi.normalize(a), st.lastGood())
        st.handshakeOk(b)
        assertEquals(AuthApi.normalize(b), st.lastGood()) // 最新一次为准
    }

    @Test fun healthProbeAloneDoesNotCount() {
        val st = RouteStats()
        st.ok(a, 300) // 探测通了不等于握手通了
        assertNull(st.lastGood())
    }

    @Test fun failureOfThatEntryInvalidatesButOthersDoNot() {
        val st = RouteStats()
        st.handshakeOk(a)
        st.fail(b)
        assertEquals(AuthApi.normalize(a), st.lastGood())
        st.handshakeFail(a)
        assertNull(st.lastGood())
    }

    @Test fun slowMatchedEchoDoesNotInvalidateLastGood() {
        val st = RouteStats()
        st.handshakeOk(a)
        st.echo(a, 300)
        assertEquals(AuthApi.normalize(a), st.lastGood())
        st.echo(a, 9_000) // 慢 pong 只说明链路慢，仍记录实际延迟并保留最近成功入口
        assertEquals(AuthApi.normalize(a), st.lastGood())
        assertEquals(0.0, st.failRate(a)!!, 0.0)
    }

    @Test fun clearOnNetworkChange() {
        val st = RouteStats()
        st.handshakeOk(a)
        st.clear()
        assertNull(st.lastGood())
    }

    @Test fun failuresWhileCoreRestartingAreNotTheEntrysFault() {
        val st = RouteStats()
        st.handshakeOk(a)
        st.holdForRestart()
        st.fail(a); st.handshakeFail(a)
        assertEquals(AuthApi.normalize(a), st.lastGood())
    }
}

// 连接协议（T-375 / T-379 / T-384）对 MockWebServer 跑真实帧：hello 带 epoch 和 proto；连上过之后收到 reset 要整页重拉（dataResets）；
// Core 回 client_too_old 停在 Outdated、切网 / 回前台不自动重连，用户点重试才连；Core 说 bye 或重连后 started_at 变了，断开不记成入口坏了。
package dev.yoli.pam.net

import dev.yoli.pam.proto.Backoff
import dev.yoli.pam.proto.FrameCodec
import dev.yoli.pam.proto.Proto
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.str
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.JsonObject
import okhttp3.OkHttpClient
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

class ConnProtocolTest {
    private lateinit var server: MockWebServer
    private lateinit var scope: CoroutineScope
    private val http = OkHttpClient()
    private val base = "http://core.test:18810"

    private class FakeCore(val onFrame: FakeCore.(JsonObject) -> Unit) : WebSocketListener() {
        val received = LinkedBlockingQueue<JsonObject>()
        lateinit var ws: WebSocket
        override fun onOpen(webSocket: WebSocket, response: Response) { ws = webSocket }
        override fun onMessage(webSocket: WebSocket, text: String) {
            val o = FrameCodec.json.parseToJsonElement(text) as JsonObject
            received.put(o); onFrame(o)
        }
        fun send(s: String) = ws.send(s)
        fun hello(): JsonObject {
            while (true) { val f = received.poll(5, TimeUnit.SECONDS) ?: error("timeout waiting hello"); if (f.str("type") == "hello") return f }
        }
    }

    private fun core(helloOk: String) = FakeCore { f ->
        when (f.str("type")) {
            "hello" -> send(helloOk)
            "ping" -> send("""{"type":"pong"}""")
        }
    }

    private val seq = object : CoreClient.SeqStore {
        override var lastSeq: Long = 0
        override var epoch: String? = null
    }

    private fun client(stats: RouteStats = RouteStats()) = CoreClient(
        http, scope,
        credentials = { Credentials(server.url("/v1/ws").toString().replace("http", "ws"), "tok", "node-1", base = base) },
        refreshAuth = { false }, seqStore = seq,
        backoff = Backoff(initialMs = 50, maxMs = 200), stats = stats,
    )

    private suspend fun connected(c: CoreClient) = withTimeout(5_000) { c.state.first { it is ConnState.Connected } }

    @Before fun setUp() {
        server = MockWebServer(); server.start()
        scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    }

    @After fun tearDown() { scope.cancel(); runCatching { server.close() } }

    @Test fun helloCarriesEpochAndProtoAndResetAfterConnectedReloads() = runBlocking {
        val first = core("""{"type":"hello_ok","core_id":"c","seq":5,"epoch":"ep1"}""")
        val second = core("""{"type":"hello_ok","core_id":"c","seq":9000,"epoch":"ep1","reset":true,"reset_reason":"gap"}""")
        val third = core("""{"type":"hello_ok","core_id":"c","seq":9001,"epoch":"ep2","reset":true,"reset_reason":"epoch"}""")
        listOf(first, second, third).forEach { server.enqueue(MockResponse().withWebSocketUpgrade(it)) }
        val c = client()
        c.start()
        connected(c)
        val h1 = first.hello()
        assertEquals(Proto.VERSION.toLong(), h1.long("proto"))
        assertNull(h1["epoch"]) // 第一次没有纪元
        assertEquals(0, c.dataResets.value)
        assertEquals("ep1", seq.epoch)
        first.ws.close(1001, "going away")
        assertEquals("ep1", second.hello().str("epoch"))
        withTimeout(5_000) { c.dataResets.first { it == 1 } } // 落后超过补推上限：整页重拉，不悄悄缺一段
        assertEquals(9000L, seq.lastSeq)
        second.ws.close(1001, "going away")
        third.hello()
        withTimeout(5_000) { c.dataResets.first { it == 2 } } // 别的设备重置 / 导入：同样重拉，记下新纪元
        withTimeout(5_000) { while (seq.epoch != "ep2") delay(10) }
        c.stop()
    }

    @Test fun firstConnectResetDoesNotReload() = runBlocking {
        seq.lastSeq = 50; seq.epoch = "old"
        val only = core("""{"type":"hello_ok","core_id":"c","seq":3,"epoch":"new","reset":true,"reset_reason":"epoch"}""")
        server.enqueue(MockResponse().withWebSocketUpgrade(only))
        val c = client()
        c.start()
        connected(c)
        assertEquals("old", only.hello().str("epoch"))
        assertEquals(0, c.dataResets.value) // 这个进程里还没拉过数据，没有要作废的
        assertEquals(3L, seq.lastSeq)
        c.stop()
    }

    @Test fun clientTooOldWaitsForUserRetry() = runBlocking {
        val old = FakeCore { f -> if (f.str("type") == "hello") { send("""{"type":"error","error":{"code":"client_too_old","message":"升级","proto":2,"min_proto":2}}"""); ws.close(4426, null) } }
        server.enqueue(MockResponse().withWebSocketUpgrade(old))
        val c = client()
        c.start()
        assertEquals(ConnState.Outdated("client"), withTimeout(5_000) { c.state.first { it is ConnState.Outdated } })
        c.reconnectNow() // 切网 / 回前台的自动重连：不连
        c.probeNow()
        delay(500)
        assertEquals(1, server.requestCount)
        assertTrue(c.state.value is ConnState.Outdated)
        server.enqueue(MockResponse().withWebSocketUpgrade(core("""{"type":"hello_ok","core_id":"c","seq":1}""")))
        c.reconnectNow(user = true) // 升级后用户点重试
        connected(c)
        c.stop()
    }

    @Test fun protoIssueSaysWhichSideToUpgrade() {
        assertEquals("client", Proto.issue(errorCode = "client_too_old"))
        assertNull(Proto.issue(errorCode = "unauthorized"))
        assertNull(Proto.issue(coreProto = Proto.VERSION))
        assertEquals(if (Proto.MIN_CORE > 0) "core" else null, Proto.issue(coreProto = null)) // 老 Core 不带 proto 算 0
        assertEquals("core", Proto.issue(coreProto = 1, minCore = 2))
    }

    @Test fun restartOrByeIsNotCountedAgainstRoute() = runBlocking {
        val stats = RouteStats()
        val a = core("""{"type":"hello_ok","core_id":"c","seq":1,"started_at":100}""")
        val b = core("""{"type":"hello_ok","core_id":"c","seq":1,"started_at":200}""") // Core 重启过
        val d = core("""{"type":"hello_ok","core_id":"c","seq":1,"started_at":200}""") // 同一个 Core 进程
        val e = core("""{"type":"hello_ok","core_id":"c","seq":1,"started_at":200}""")
        listOf(a, b, d, e).forEach { server.enqueue(MockResponse().withWebSocketUpgrade(it)) }
        val c = client(stats)
        c.start()
        connected(c); a.hello()
        a.ws.close(1001, "going away")
        b.hello(); connected(c)
        delay(100)
        assertEquals(0.0, stats.failRate(base) ?: 0.0, 0.0) // started_at 变了：Core 重启，不算入口坏
        b.ws.close(1001, "going away")
        d.hello(); connected(c)
        delay(100)
        val r = stats.failRate(base) ?: 0.0
        assertTrue("同一个 Core 进程上断开要记一次", r > 0.0)
        d.send("""{"type":"bye","reason":"stopping"}""")
        delay(100)
        d.ws.close(1001, "going away")
        e.hello(); connected(c)
        delay(100)
        assertTrue("说了 bye 的断开不记：只因握手通了往下降", (stats.failRate(base) ?: 0.0) < r)
        c.stop()
    }

    @Test fun byeHoldsRouteFailuresUntilNextHandshake() {
        var now = 1_000_000L
        val st = RouteStats { now }
        st.ok(base, 30)
        st.holdForRestart()
        st.fail(base); st.handshakeFail(base); st.handshakeFail(base)
        assertEquals(30.0, st.cost(base)!!, 0.01)
        assertFalse(st.demoted(base))
        st.handshakeOk(base)
        st.fail(base)
        assertTrue(st.cost(base)!! > 30.0)
        val st2 = RouteStats { now }
        st2.holdForRestart(); now += RouteStats.RESTART_HOLD_MS + 1 // 说了 bye 却一直没回来：过了窗口照常记
        st2.fail(base)
        assertTrue(st2.failRate(base)!! > 0.0)
    }

    @Test fun dropCountsOnlyWithinSameCoreProcess() {
        assertFalse(RouteStats.dropCountsAgainstRoute(true, 5, 5))
        assertFalse(RouteStats.dropCountsAgainstRoute(false, 5, 9))
        assertTrue(RouteStats.dropCountsAgainstRoute(false, 5, 5))
        assertTrue(RouteStats.dropCountsAgainstRoute(false, null, 9)) // 老 Core 不带 started_at：照旧记
    }
}

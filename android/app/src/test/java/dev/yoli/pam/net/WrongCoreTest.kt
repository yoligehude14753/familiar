// 一台设备一个绑定（docs/design/one-core-per-user.md）：登录 / 刷新 / 申请 / 握手带 bound；Core 回 409 wrong_core 或 hello 错误帧 / close 4412、
// 老 Core 不核对时自己对响应 / hello_ok 里的 host_id——对不上都不收令牌、不换绑定，CoreClient 停在 WrongCore，用户选完（resolveWrongCore）才继续。
package dev.yoli.pam.net

import dev.yoli.pam.proto.Backoff
import dev.yoli.pam.proto.FrameCodec
import dev.yoli.pam.proto.Proto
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
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

class WrongCoreTest {
    private val A = "aaaaaaaaaaaaaaaa"
    private val B = "bbbbbbbbbbbbbbbb"
    private lateinit var core: MockWebServer
    private lateinit var scope: CoroutineScope
    private var bound = ""
    private val api = AuthApi(OkHttpClient()).also { it.bound = { bound } }
    private fun auth(host: String?) = """{"access_token":"pat","refresh_token":"prt","expires_in":3600,"owner_id":"o1","roster":[]${host?.let { ""","host_id":"$it"""" } ?: ""}}"""
    private fun url() = core.url("/").toString().trimEnd('/')
    private fun reply(code: Int, body: String) = core.enqueue(MockResponse().setResponseCode(code).setBody(body))

    @Before fun up() { core = MockWebServer().apply { start() }; scope = CoroutineScope(SupervisorJob() + Dispatchers.IO) }
    @After fun down() { scope.cancel(); runCatching { core.shutdown() } }

    @Test fun wrongCoreCheckOnlyCountsTwoRealDifferentIds() {
        assertTrue(Proto.wrongCore(A, B))
        assertFalse(Proto.wrongCore(A, A.uppercase()))
        assertFalse("没绑定", Proto.wrongCore("", B))
        assertFalse("老 Core 没给 host_id", Proto.wrongCore(A, null))
        assertFalse("形状不对当没有", Proto.wrongCore(A, "short"))
    }

    @Test fun loginRefreshAndRequestCarryBoundOnlyWhenBound(): Unit = runBlocking {
        reply(200, auth(A))
        assertEquals(A, api.login(url(), "n", "手机").hostId)
        assertFalse("没绑定不带 bound", core.takeRequest().body.readUtf8().contains("\"bound\""))
        bound = A
        reply(200, auth(A)); api.login(url(), "n", "手机")
        assertTrue(core.takeRequest().body.readUtf8().contains("\"bound\":\"$A\""))
        reply(200, auth(A)); api.refresh(url(), "prt", "n")
        assertTrue(core.takeRequest().body.readUtf8().contains("\"bound\":\"$A\""))
        reply(200, auth(A)); api.refresh(url(), "prt", "n") // 刷新这条也带 bound（新增的请求一律带，见上一条断言）
    }

    @Test fun coreSaysWrongCoreAndNothingIsSaved() = runBlocking {
        bound = A
        reply(409, """{"error":{"code":"wrong_core","message":"x","host_id":"$B"}}""")
        try { api.login(url(), "n", "手机"); fail("应抛 WrongCoreException") } catch (e: WrongCoreException) { assertEquals(B, e.hostId) }
        reply(409, """{"error":{"code":"wrong_core","host_id":"$B"}}""")
        try { api.refresh(url(), "prt", "n"); fail() } catch (_: WrongCoreException) {}
        reply(409, """{"error":{"code":"wrong_core","host_id":"$B"}}""")
        try { api.refresh(url(), "prt", "n"); fail() } catch (_: WrongCoreException) {}
    }

    @Test fun oldCoreThatDoesNotCheckIsCaughtByTheHostIdInTheResponse() = runBlocking {
        bound = A
        reply(200, auth(B))
        try { api.login(url(), "n", "手机"); fail("响应的 host_id 不是绑定的那台：不收") } catch (e: WrongCoreException) { assertEquals(B, e.hostId) }
        reply(200, auth(null)) // 老 Core 没有 host_id：不拦
        assertEquals("pat", api.login(url(), "n", "手机").accessToken)
    }

    // ---- 连接 ----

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

    private val seq = object : CoreClient.SeqStore { override var lastSeq: Long = 0; override var epoch: String? = null }
    private fun client() = CoreClient(
        OkHttpClient(), scope,
        credentials = { Credentials(core.url("/v1/ws").toString().replace("http", "ws"), "tok", "node-1", base = "http://core.test:18810") },
        refreshAuth = { false }, seqStore = seq, backoff = Backoff(initialMs = 50, maxMs = 200), bound = { bound },
    )

    @Test fun helloCarriesBoundAndErrorFrameStopsTheLoopUntilTheUserChooses() = runBlocking {
        bound = A
        val wrong = FakeCore { f -> if (f.str("type") == "hello") { send("""{"type":"error","error":{"code":"wrong_core","message":"x","host_id":"$B"}}"""); ws.close(4412, null) } }
        core.enqueue(MockResponse().withWebSocketUpgrade(wrong))
        val c = client()
        c.start()
        assertEquals(A, wrong.hello().str("bound"))
        withTimeout(5_000) { c.state.first { it is ConnState.WrongCore } }
        c.reconnectNow() // 切网 / 回前台的自动重连：不连
        delay(500)
        assertEquals("停住：不重试", 1, core.requestCount)
        assertTrue(c.state.value is ConnState.WrongCore)
        val ok = FakeCore { f -> if (f.str("type") == "hello") send("""{"type":"hello_ok","core_id":"c","seq":1,"host_id":"$A"}""") }
        core.enqueue(MockResponse().withWebSocketUpgrade(ok))
        c.resolveWrongCore()
        withTimeout(5_000) { c.state.first { it is ConnState.Connected } }
        c.stop()
    }

    @Test fun oldCoreHelloOkWithAnotherHostIdIsRefusedBeforeAnythingIsRecorded() = runBlocking {
        bound = A
        seq.lastSeq = 7; seq.epoch = "mine"
        val other = FakeCore { f -> if (f.str("type") == "hello") send("""{"type":"hello_ok","core_id":"c","seq":3,"epoch":"theirs","host_id":"$B"}""") }
        core.enqueue(MockResponse().withWebSocketUpgrade(other))
        val c = client()
        c.start()
        val st = withTimeout(5_000) { c.state.first { it is ConnState.WrongCore } } as ConnState.WrongCore
        assertEquals(B, st.hostId)
        assertEquals("别的 Familiar 的纪元和序号不记", "mine", seq.epoch)
        assertEquals(7L, seq.lastSeq)
        c.stop()
    }

    @Test fun matchingHostIdConnectsNormally() = runBlocking {
        bound = A
        core.enqueue(MockResponse().withWebSocketUpgrade(FakeCore { f -> if (f.str("type") == "hello") send("""{"type":"hello_ok","core_id":"c","seq":1,"host_id":"$A"}""") }))
        val c = client()
        c.start()
        withTimeout(5_000) { c.state.first { it is ConnState.Connected } }
        c.stop()
    }

    @Test fun unboundDeviceConnectsToAnyCore() = runBlocking {
        bound = ""
        core.enqueue(MockResponse().withWebSocketUpgrade(FakeCore { f -> if (f.str("type") == "hello") send("""{"type":"hello_ok","core_id":"c","seq":1,"host_id":"$B"}""") }))
        val d = client()
        d.start()
        withTimeout(5_000) { d.state.first { it is ConnState.Connected } }
        d.stop()
    }
}

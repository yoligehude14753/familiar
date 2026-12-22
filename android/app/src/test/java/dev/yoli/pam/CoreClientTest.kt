// CoreClient 对 MockWebServer 跑真实 WS 帧：hello 带 last_seq、req/res 配对、事件记 seq、
// invoke → client.invoke.result（含重投去重）、断线退避重连并带新的 last_seq、hello 被拒走刷新。
package dev.yoli.pam

import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.CoreClient
import dev.yoli.pam.net.Credentials
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.Backoff
import dev.yoli.pam.proto.FrameCodec
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.str
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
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
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

class CoreClientTest {
    private companion object {
        // 鉴权刷新包含两次 WebSocket 握手，首轮运行可能超过 5 秒。
        const val AUTH_WAIT_MS = 15_000L
    }

    private lateinit var server: MockWebServer
    private lateinit var scope: CoroutineScope
    private val http = OkHttpClient()

    /** 假 Core：记录收到的帧，按脚本回帧。每条连接一个实例。 */
    private class FakeCore(val onFrame: FakeCore.(JsonObject) -> Unit) : WebSocketListener() {
        val received = LinkedBlockingQueue<JsonObject>()
        lateinit var ws: WebSocket
        override fun onOpen(webSocket: WebSocket, response: Response) { ws = webSocket }
        override fun onMessage(webSocket: WebSocket, text: String) {
            val o = FrameCodec.json.parseToJsonElement(text) as JsonObject
            received.put(o)
            onFrame(o)
        }
        fun send(s: String) = ws.send(s)
        fun next(): JsonObject = received.poll(5, TimeUnit.SECONDS) ?: error("timeout waiting frame")
        fun nextOfType(t: String, method: String? = null): JsonObject {
            while (true) { val f = next(); if (f.str("type") == t && (method == null || f.str("method") == method)) return f }
        }
    }

    private val seq = object : CoreClient.SeqStore { override var lastSeq: Long = 0 }

    private fun client(token: () -> String = { "tok" }, refresh: suspend () -> Boolean = { false }, ping: Long = 30_000, pongTimeout: Long = 15_000) = CoreClient(
        http, scope,
        credentials = { Credentials(server.url("/v1/ws").toString().replace("http", "ws"), token(), "node-1") },
        refreshAuth = refresh, seqStore = seq,
        pingIntervalMs = ping, pongTimeoutMs = pongTimeout,
        backoff = Backoff(initialMs = 50, maxMs = 200),
    )

    private fun standardCore(coreId: String = "heyi") = FakeCore { f ->
        when (f.str("type")) {
            "hello" -> if (f.str("pairing_token") != null)
                send("""{"type":"hello_ok","core_id":"$coreId","seq":5,"auth":{"access_token":"pat","refresh_token":"prt","owner_id":"o1","roster":[]}}""")
            else send("""{"type":"hello_ok","core_id":"$coreId","seq":5}""")
            "ping" -> send("""{"type":"pong"}""")
            "req" -> when (f.str("method")) {
                "chat.stream" -> {
                    send("""{"type":"res","id":"${f.str("id")}","ok":true,"result":{"message_id":"m1","session_id":"s1"}}""")
                    send("""{"type":"event","event":"delta.message_done","payload":{"session_id":"s1","message_id":"m1","text":"你好"},"seq":6,"ts_ms":1}""")
                }
                "nope" -> send("""{"type":"res","id":"${f.str("id")}","ok":false,"error":{"code":"not_found","message":"没有"}}""")
                else -> send("""{"type":"res","id":"${f.str("id")}","ok":true,"result":{}}""")
            }
        }
    }

    @Before fun setUp() {
        server = MockWebServer(); server.start()
        scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        seq.lastSeq = 0
    }

    @After fun tearDown() {
        scope.cancel(); runCatching { server.close() } // 服务端 WS 可能仍挂着，关闭超时不算失败
    }

    @Test fun helloReqResEventAndSeq() = runBlocking {
        seq.lastSeq = 3
        val core = standardCore()
        server.enqueue(MockResponse().withWebSocketUpgrade(core))
        val c = client()
        c.start()
        withTimeout(5_000) { c.state.first { it is ConnState.Connected } }
        val hello = core.nextOfType("hello")
        assertEquals("tok", hello.str("access_token")); assertEquals("node-1", hello.str("node_id")); assertEquals(3L, hello.long("last_seq"))

        val evDeferred = scope.async { withTimeout(5_000) { c.events.first() } }
        kotlinx.coroutines.delay(50)
        val r = c.request("chat.stream", jsonOf("text" to "你好"))
        assertEquals("s1", r.str("session_id"))
        val ev = evDeferred.await()
        assertEquals("delta.message_done", ev.event); assertEquals("你好", ev.payload.str("text"))
        assertEquals(6L, seq.lastSeq)

        val err = runCatching { c.request("nope") }.exceptionOrNull()
        assertTrue(err is RpcException); assertEquals("not_found", (err as RpcException).code)
        c.stop()
    }

    @Test fun invokeIsExecutedAnsweredAndDeduped() = runBlocking {
        val calls = AtomicInteger()
        val core = standardCore()
        server.enqueue(MockResponse().withWebSocketUpgrade(core))
        val c = client()
        c.invokeHandler = { f -> calls.incrementAndGet(); jsonOf("level" to 77, "cmd" to f.command) }
        c.start()
        withTimeout(5_000) { c.state.first { it is ConnState.Connected } }
        core.nextOfType("hello")
        val inv = """{"type":"invoke","id":"inv_1","command":"device.battery","params":{},"timeout_ms":10000}"""
        core.send(inv); core.send(inv) // 重投
        val res = core.nextOfType("req", "client.invoke.result")
        val p = res.obj("params")!!
        assertEquals("inv_1", p.str("invoke_id")); assertEquals("true", p["ok"].toString()); assertEquals(77L, p.obj("result")!!.long("level"))
        kotlinx.coroutines.delay(300)
        assertEquals(1, calls.get())

        c.invokeHandler = { throw RpcException("permission_denied", "没给") }
        core.send("""{"type":"invoke","id":"inv_2","command":"location.get","params":{}}""")
        val bad = core.nextOfType("req", "client.invoke.result").obj("params")!!
        assertEquals("false", bad["ok"].toString()); assertEquals("permission_denied", bad.obj("error")!!.str("code"))
        c.stop()
    }

    @Test fun resetHelloAdoptsCoreSeqSoNextReconnectResumes() = runBlocking {
        seq.lastSeq = 9000 // 迁移前那台 Core 的序号
        val fresh = FakeCore { f ->
            when (f.str("type")) {
                "hello" -> send("""{"type":"hello_ok","core_id":"daheng","seq":40,"reset":true}""")
                "ping" -> send("""{"type":"pong"}""")
            }
        }
        val second = standardCore("daheng")
        server.enqueue(MockResponse().withWebSocketUpgrade(fresh))
        server.enqueue(MockResponse().withWebSocketUpgrade(second))
        val c = client()
        c.start()
        withTimeout(5_000) { c.state.first { it is ConnState.Connected } }
        assertEquals(9000L, fresh.nextOfType("hello").long("last_seq"))
        withTimeout(5_000) { while (seq.lastSeq != 40L) kotlinx.coroutines.delay(10) }
        fresh.ws.close(1001, "going away")
        assertEquals(40L, second.nextOfType("hello").long("last_seq"))
        c.stop()
    }

    @Test fun reconnectsAfterDropWithLatestSeq() = runBlocking {
        val first = standardCore("a")
        val second = standardCore("b")
        server.enqueue(MockResponse().withWebSocketUpgrade(first))
        server.enqueue(MockResponse().withWebSocketUpgrade(second))
        val c = client()
        c.start()
        withTimeout(5_000) { c.state.first { it == ConnState.Connected("a") } }
        first.nextOfType("hello")
        first.send("""{"type":"event","event":"feed.updated","payload":{},"seq":41}""")
        withTimeout(5_000) { while (seq.lastSeq != 41L) kotlinx.coroutines.delay(10) }
        first.ws.close(1001, "going away")
        withTimeout(5_000) { c.state.first { it == ConnState.Connected("b") } }
        assertEquals(41L, second.nextOfType("hello").long("last_seq"))
        c.stop()
    }

    @Test fun deadConnectionDetectedByMissingPong() = runBlocking {
        val silent = FakeCore { f -> if (f.str("type") == "hello") send("""{"type":"hello_ok","core_id":"x","seq":0}""") } // 不回 pong
        val ok = standardCore("y")
        server.enqueue(MockResponse().withWebSocketUpgrade(silent))
        server.enqueue(MockResponse().withWebSocketUpgrade(ok))
        val c = client(ping = 100, pongTimeout = 100)
        c.start()
        withTimeout(5_000) { c.state.first { it == ConnState.Connected("x") } }
        assertEquals("ping", run { silent.nextOfType("hello"); silent.nextOfType("ping").str("type") })
        withTimeout(5_000) { c.state.first { it == ConnState.Connected("y") } }
        c.stop()
    }

    @Test fun stalledTurnProbesAndReconnectsFast() = runBlocking {
        // 回复进行中连接变半开（切网后旧路径）：收到 res 后再没任何帧、也不回 pong → 约 2 s 补 ping + 3 s 判死，远早于空闲心跳（30 s）
        val stalled = FakeCore { f ->
            when (f.str("type")) {
                "hello" -> send("""{"type":"hello_ok","core_id":"x","seq":0}""")
                "req" -> send("""{"type":"res","id":"${f.str("id")}","ok":true,"result":{"message_id":"m1","session_id":"s1"}}""")
            }
        }
        server.enqueue(MockResponse().withWebSocketUpgrade(stalled))
        server.enqueue(MockResponse().withWebSocketUpgrade(standardCore("y")))
        val c = client(ping = 30_000, pongTimeout = 3_000)
        c.start()
        withTimeout(5_000) { c.state.first { it == ConnState.Connected("x") } }
        c.request("chat.stream", dev.yoli.pam.proto.jsonOf("text" to "hi"))
        val t0 = System.currentTimeMillis()
        assertEquals("ping", run { stalled.nextOfType("ping").str("type") })
        withTimeout(8_000) { c.state.first { it == ConnState.Connected("y") } }
        assertTrue(System.currentTimeMillis() - t0 < 7_000)
        c.stop()
    }

    @Test fun forceReconnectResumesFromLastSeq() = runBlocking {
        val a = standardCore("a")
        val b = standardCore("b")
        server.enqueue(MockResponse().withWebSocketUpgrade(a))
        server.enqueue(MockResponse().withWebSocketUpgrade(b))
        val c = client()
        c.start()
        withTimeout(5_000) { c.state.first { it == ConnState.Connected("a") } }
        a.send("""{"type":"event","event":"x","payload":{},"seq":42,"ts_ms":1}""")
        withTimeout(5_000) { while (seq.lastSeq < 42) kotlinx.coroutines.delay(10) }
        c.forceReconnect() // 默认网络换了
        withTimeout(3_000) { c.state.first { it == ConnState.Connected("b") } }
        assertEquals(42L, b.nextOfType("hello").long("last_seq"))
        c.stop()
    }

    @Test fun authRejectedRefreshesThenFailsWhenRefreshFails() = runBlocking {
        val refreshed = AtomicInteger()
        var token = "old"
        val reject = FakeCore { f -> if (f.str("type") == "hello") send("""{"type":"error","error":{"code":"unauthorized","message":"bad"}}""") }
        val good = standardCore("ok")
        server.enqueue(MockResponse().withWebSocketUpgrade(reject))
        server.enqueue(MockResponse().withWebSocketUpgrade(good))
        val c = client(token = { token }, refresh = { refreshed.incrementAndGet(); token = "new"; true })
        c.start()
        withTimeout(AUTH_WAIT_MS) { c.state.first { it == ConnState.Connected("ok") } }
        assertEquals(1, refreshed.get())
        assertEquals("new", good.nextOfType("hello").str("access_token"))
        assertEquals(null, c.lastRejection) // 连上后清掉
        c.stop()

        // 每条被拒的连接各用一个 listener：回包直接写到该连接的 webSocket，不共享可变 ws 引用
        repeat(6) {
            server.enqueue(MockResponse().withWebSocketUpgrade(object : WebSocketListener() {
                override fun onMessage(webSocket: WebSocket, text: String) {
                    val f = FrameCodec.json.parseToJsonElement(text) as JsonObject
                    if (f.str("type") == "hello") webSocket.send("""{"type":"error","error":{"code":"unauthorized","message":"bad"}}""")
                }
            }))
        }
        val c2 = client(refresh = { false })
        c2.start()
        val st = withTimeout(AUTH_WAIT_MS) { c2.state.first { it is ConnState.AuthFailed } }
        assertEquals("bad", (st as ConnState.AuthFailed).message)
        // 被拒的原因留给上层说明「为什么要重新登录」（不是换了 Core，只是令牌不认）
        assertEquals(CoreClient.Rejection("bad", coreChanged = false), c2.lastRejection)
        c2.stop() // 鉴权失败后按退避继续重试（onboarding-empty §8.1），测试结束要停掉
    }

    @Test fun requestFailsFastWhenOffline() = runBlocking {
        server.shutdown()
        val c = client()
        val e = runCatching { c.request("core.status", waitConnectedMs = 300) }.exceptionOrNull()
        assertTrue(e is RpcException); assertEquals("offline", (e as RpcException).code)
        assertTrue(c.state.value is ConnState.Waiting || c.state.value is ConnState.Connecting)
        c.stop()
    }

    /** hello 之前就断（health 通、WS / Noise 握手不通）：记下这次的地址，下次挑路绕开；连上后清空 */
    @Test fun dropBeforeHelloMarksPathUntilConnected() = runBlocking {
        val silent = FakeCore { f -> if (f.str("type") == "hello") ws.close(1011, "busy") }
        server.enqueue(MockResponse().withWebSocketUpgrade(silent))
        server.enqueue(MockResponse().withWebSocketUpgrade(standardCore()))
        val seen = mutableListOf<String?>()
        lateinit var c: CoreClient
        c = CoreClient(
            http, scope,
            credentials = { seen += c.lastFailedUrl; Credentials(server.url("/v1/ws").toString().replace("http", "ws"), "tok", "node-1", base = "https://path-a") },
            refreshAuth = { false }, seqStore = seq, backoff = Backoff(initialMs = 50, maxMs = 200),
        )
        c.start()
        withTimeout(5_000) { c.state.first { it is ConnState.Connected } }
        assertEquals(listOf(null, "https://path-a"), seen.take(2)) // 第二次取凭据时已知道 path-a 刚失败
        assertEquals(null, c.lastFailedUrl)
        c.stop()
    }

    /** 中继入口 hello 前失败（Core 正在重连中继：503 / 1012）：第一次原地再试同一条、不记失败；第二次才记，App.reach 换名册下一条 */
    @Test fun relayDropBeforeHelloRetriesInPlaceOnce() = runBlocking {
        val drop = { FakeCore { f -> if (f.str("type") == "hello") ws.close(1012, "host offline") } }
        server.enqueue(MockResponse().withWebSocketUpgrade(drop()))
        server.enqueue(MockResponse().withWebSocketUpgrade(drop()))
        server.enqueue(MockResponse().withWebSocketUpgrade(standardCore()))
        val relay = "https://relay.example/h/abcdefghijklmnop"
        val seen = mutableListOf<String?>()
        lateinit var c: CoreClient
        c = CoreClient(
            http, scope,
            credentials = { seen += c.lastFailedUrl; Credentials(server.url("/v1/ws").toString().replace("http", "ws"), "tok", "node-1", base = relay) },
            refreshAuth = { false }, seqStore = seq, backoff = Backoff(initialMs = 50, maxMs = 200), relayRetryMs = 100,
        )
        c.start()
        withTimeout(5_000) { c.state.first { it is ConnState.Connected } }
        assertEquals(listOf(null, null, relay), seen.take(3)) // 第一次失败原地重试不记；第二次失败才记
        assertEquals(null, c.lastFailedUrl)
        c.stop()
    }

    /** 扫码加入：hello 发出后连接被 1012 掐掉（Core 到中继的线断了）——窗口内每隔 joinRetryMs 再来，不记失败、不走退避，第三次连上；hello 带的还是同一个加入码 */
    @Test fun joinRetriesEveryFewSecondsInsideTheWindowAndKeepsTheSameCode() = runBlocking {
        val drop = { FakeCore { f -> if (f.str("type") == "hello") ws.close(1012, "host offline") } }
        val d1 = drop(); val d2 = drop(); val ok = standardCore()
        server.enqueue(MockResponse().withWebSocketUpgrade(d1))
        server.enqueue(MockResponse().withWebSocketUpgrade(d2))
        server.enqueue(MockResponse().withWebSocketUpgrade(ok))
        val relay = "https://relay.example/h/abcdefghijklmnop"
        val c = CoreClient(
            http, scope,
            credentials = { Credentials(server.url("/v1/ws").toString().replace("http", "ws"), "", "node-1", base = relay, pairingToken = "ppt_x") },
            refreshAuth = { false }, seqStore = seq, backoff = Backoff(initialMs = 5_000, maxMs = 5_000), joinRetryMs = 100, joinWindowMs = 10_000,
        )
        c.beginJoin()
        c.start()
        withTimeout(5_000) { c.state.first { it is ConnState.Connected } } // 退避 5 秒的话进不来：加入走的是固定间隔
        for (core in listOf(d1, d2, ok)) assertEquals("ppt_x", core.nextOfType("hello").str("pairing_token"))
        assertEquals(null, c.lastFailedUrl)
        assertFalse(c.joinWindowOpen()) // 连上拿到令牌后窗口收起
        c.stop()
    }

    /** 加入窗口用完（这里 150 ms）：不再为同一操作授权新的带配对令牌握手（J12），也不空转轰炸入口 */
    @Test fun joinWindowExpiryNeverAuthorizesFurtherRedemption() = runBlocking {
        repeat(6) { server.enqueue(MockResponse().withWebSocketUpgrade(FakeCore { f -> if (f.str("type") == "hello") ws.close(1012, "host offline") })) }
        val relay = "https://relay.example/h/abcdefghijklmnop"
        val c = CoreClient(
            http, scope,
            credentials = { Credentials(server.url("/v1/ws").toString().replace("http", "ws"), "", "node-1", base = relay, pairingToken = "ppt_x") },
            refreshAuth = { false }, seqStore = seq, backoff = Backoff(initialMs = 50, maxMs = 200), relayRetryMs = 50, joinRetryMs = 100, joinWindowMs = 150,
        )
        c.beginJoin()
        c.start()
        delay(650)
        assertFalse("窗口过期不能停在 Connected", c.state.value is ConnState.Connected)
        assertFalse("窗口已过期", c.joinWindowOpen())
        val stopped = server.requestCount
        delay(450)
        assertEquals("窗口过期后不得再发起新的兑换握手", stopped, server.requestCount)
        c.stop()
    }

    @Test fun joinRetryRuleIsSixtySecondsEveryTwoAndHandshakeMatchesTheWebTwenty() {
        assertEquals(60_000L, dev.yoli.pam.net.JoinRetry.WINDOW_MS)
        assertEquals(2_000L, dev.yoli.pam.net.JoinRetry.EVERY_MS)
        assertEquals(20_000L, dev.yoli.pam.net.JoinRetry.HANDSHAKE_MS)
        assertTrue(dev.yoli.pam.net.JoinRetry.windowOpen(1_000, 60_999))
        assertFalse(dev.yoli.pam.net.JoinRetry.windowOpen(1_000, 61_000))
        assertFalse(dev.yoli.pam.net.JoinRetry.windowOpen(null, 1))
    }
}

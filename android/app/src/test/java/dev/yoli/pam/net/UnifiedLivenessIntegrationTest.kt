// 统一存活状态机对真实 WS 帧的集成回归：赢家 hello 的真实耗时决定探测预算；唯一 ping 带 probe_id；
// 同一 coreId 快速重连仍有独立连接代次；慢但持续入站不被误断。
package dev.yoli.pam.net

import dev.yoli.pam.net.Liveness.ProbeReason
import dev.yoli.pam.proto.Backoff
import dev.yoli.pam.proto.FrameCodec
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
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
import kotlinx.serialization.json.JsonPrimitive
import okhttp3.OkHttpClient
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

class UnifiedLivenessIntegrationTest {
    private lateinit var server: MockWebServer
    private lateinit var scope: CoroutineScope
    private val http = OkHttpClient()
    private val seq = object : CoreClient.SeqStore { override var lastSeq: Long = 0 }

    private class Peer(
        val coreId: String,
        val helloDelayMs: Long = 0,
        val answerReq: Boolean = true,
        val answerPing: Boolean = true,
        val responseTag: String = coreId,
    ) : WebSocketListener() {
        val pings = CopyOnWriteArrayList<JsonObject>()
        val requests = CopyOnWriteArrayList<JsonObject>()
        val connections = AtomicInteger(0)
        @Volatile var ws: WebSocket? = null
        override fun onOpen(webSocket: WebSocket, response: Response) { ws = webSocket; connections.incrementAndGet() }
        override fun onMessage(webSocket: WebSocket, text: String) {
            val f = FrameCodec.json.parseToJsonElement(text) as JsonObject
            when (f.str("type")) {
                "hello" -> Thread {
                    if (helloDelayMs > 0) Thread.sleep(helloDelayMs)
                    runCatching { webSocket.send("""{"type":"hello_ok","core_id":"$coreId","seq":0}""") }
                }.start()
                "ping" -> {
                    pings += f
                    if (answerPing) {
                        val id = (f["probe_id"] as? JsonPrimitive)?.takeIf { !it.isString }?.content
                        webSocket.send(if (id != null) """{"type":"pong","probe_id":$id}""" else """{"type":"pong"}""")
                    }
                }
                "req" -> {
                    requests += f
                    if (answerReq) webSocket.send("""{"type":"res","id":"${f.str("id")}","ok":true,"result":{"from":"$responseTag"}}""")
                }
            }
        }
    }

    @Before fun setUp() { server = MockWebServer(); server.start(); scope = CoroutineScope(SupervisorJob() + Dispatchers.IO) }
    @After fun tearDown() { scope.cancel(); runCatching { server.close() } }

    private fun base() = "https://seed.example.net"

    @Test fun winnerHelloRttSeedsBlackholeProbeBudgetBeforeReroute() = runBlocking {
        val dead = Peer("dead", helloDelayMs = 250, answerReq = false, answerPing = false)
        val good = Peer("good")
        server.enqueue(MockResponse().withWebSocketUpgrade(dead))
        server.enqueue(MockResponse().withWebSocketUpgrade(good))
        val creds = AtomicInteger(0)
        val c = CoreClient(
            http, scope,
            credentials = { Credentials(server.url("/v1/ws").toString().replace("http", "ws"), "tok", "node-1", base = base()) },
            refreshAuth = { false }, seqStore = seq,
            pingIntervalMs = 60_000, pongTimeoutMs = 30_000,
            firstReplyMs = 50, firstProbeMs = 50, // 若没有 hello 播种，探测会在 50 ms 就判死
            backoff = Backoff(initialMs = 50, maxMs = 200), stats = RouteStats(),
        )
        c.start()
        withTimeout(5_000) { c.state.first { it is ConnState.Connected } }
        assertEquals(1L, c.generationFlow.value)
        val t0 = System.nanoTime()
        val answer = async { c.request("feed.list", timeoutMs = 10_000) }
        // 首发在 dead 上：hello≈250ms → 预算≈1000ms，随后被唯一探测判死；安全读在新连接补发成功
        val r = withTimeout(8_000) { answer.await() }
        val tookMs = (System.nanoTime() - t0) / 1_000_000
        assertEquals("good", r.str("from"))
        assertTrue("应等完由 hello 播种的 ~1s 预算，而不是 50ms 下限就误断（实际 $tookMs ms）", tookMs >= 700)
        assertTrue("黑洞仍须在有界预算内关闭恢复（实际 $tookMs ms）", tookMs < 4_000)
        assertTrue("dead 上只发过一条探测（唯一探测者）", dead.pings.size == 1)
        assertTrue("dead 上收到过带 probe_id 的探测", (dead.pings.first()["probe_id"] as? JsonPrimitive)?.takeIf { !it.isString }?.content?.toLong()?.let { it > 0 } == true)
        assertEquals("同一条安全读在新连接补发一次", 1, good.requests.count { it.str("method") == "feed.list" })
        assertEquals(2L, c.generationFlow.value)
        c.stop()
    }

    @Test fun sameCoreIdFastReconnectStillAdvancesGenerationAndPublishesNewPendingOwner() = runBlocking {
        val a = Peer("same", responseTag = "a"); val b = Peer("same", responseTag = "b")
        server.enqueue(MockResponse().withWebSocketUpgrade(a))
        server.enqueue(MockResponse().withWebSocketUpgrade(b))
        val c = CoreClient(
            http, scope,
            credentials = { Credentials(server.url("/v1/ws").toString().replace("http", "ws"), "tok", "node-1", base = base()) },
            refreshAuth = { false }, seqStore = seq,
            pingIntervalMs = 60_000, pongTimeoutMs = 30_000,
            backoff = Backoff(initialMs = 50, maxMs = 200),
        )
        c.start()
        withTimeout(5_000) { c.state.first { it is ConnState.Connected } }
        val gen1 = c.generationFlow.value
        a.ws!!.close(1001, "swap")
        withTimeout(5_000) { c.generationFlow.first { it > gen1 } }
        val gen2 = c.generationFlow.value
        assertTrue(gen2 > gen1)
        assertEquals(1L, c.generationFlow.value - gen1) // 第二次同 coreId 连接产生新代次，不被相等折叠
        assertEquals("same", (c.state.value as ConnState.Connected).coreId)
        assertEquals("b", c.request("feed.list").str("from"))
        assertEquals(0, a.requests.count { it.str("method") == "feed.list" })
        assertEquals(1, b.requests.count { it.str("method") == "feed.list" })
        c.stop()
    }

    @Test fun matchedPongWithProbeIdUpdatesRouteLatencyAndKeepsConnectionHealthy() = runBlocking {
        val core = Peer("core")
        server.enqueue(MockResponse().withWebSocketUpgrade(core))
        val stats = RouteStats()
        val c = CoreClient(
            http, scope,
            credentials = { Credentials(server.url("/v1/ws").toString().replace("http", "ws"), "tok", "node-1", base = base()) },
            refreshAuth = { false }, seqStore = seq,
            pingIntervalMs = 100, pongTimeoutMs = 500,
            backoff = Backoff(initialMs = 50, maxMs = 200), stats = stats, firstReplyMs = 60_000,
        )
        c.start()
        withTimeout(5_000) { c.state.first { it is ConnState.Connected } }
        withTimeout(3_000) { while (core.pings.isEmpty()) delay(10) }
        val id = (core.pings.first()["probe_id"] as? JsonPrimitive)?.content?.toLong()
        assertNotNull(id); assertTrue(id!! > 0)
        delay(650) // 多拍/多轮探测后仍连着（pong 匹配 + 普通活动都可解除静默）
        assertTrue(c.state.value is ConnState.Connected)
        assertEquals(1, server.requestCount)
        assertTrue("匹配 pong 应记录真实延迟而不是保持默认 1000ms 代价", stats.cost(base())!! < 1_000.0)
        c.stop()
    }
    // ---- P1-01：等待方先开始等待，随后 hello 提交，必须立即发送成功 ----

    @Test fun waiterStartedBeforeHelloCommitSucceedsOncePublished() = runBlocking {
        val helloSeen = CountDownLatch(1)
        val release = CountDownLatch(1)
        val core = object : WebSocketListener() {
            override fun onMessage(webSocket: WebSocket, text: String) {
                val f = FrameCodec.json.parseToJsonElement(text) as JsonObject
                when (f.str("type")) {
                    "hello" -> {
                        helloSeen.countDown()
                        Thread {
                            release.await(5, TimeUnit.SECONDS)
                            runCatching { webSocket.send("""{"type":"hello_ok","core_id":"wait","seq":0}""") }
                        }.start()
                    }
                    "ping" -> webSocket.send("""{"type":"pong"}""")
                    "req" -> webSocket.send("""{"type":"res","id":"${f.str("id")}","ok":true,"result":{"ok":true}}""")
                }
            }
        }
        server.enqueue(MockResponse().withWebSocketUpgrade(core))
        val c = CoreClient(
            http, scope,
            credentials = { Credentials(server.url("/v1/ws").toString().replace("http", "ws"), "tok", "node-1", base = base()) },
            refreshAuth = { false }, seqStore = seq,
            pingIntervalMs = 60_000, pongTimeoutMs = 30_000, backoff = Backoff(initialMs = 50, maxMs = 200),
        )
        c.start()
        assertTrue(helloSeen.await(5, TimeUnit.SECONDS))
        val answer = async { c.request("feed.list", timeoutMs = 5_000, waitConnectedMs = 5_000) }
        delay(100) // 等待方已挂在可发送连接状态上，hello_ok 还没提交
        val t0 = System.nanoTime()
        release.countDown()
        val r = withTimeout(5_000) { answer.await() }
        val took = (System.nanoTime() - t0) / 1_000_000
        assertTrue("hello 提交后等待者应立即拿到连接并发送成功（实际 $took ms）", took < 1_500)
        assertEquals("true", r["ok"]?.toString())
        c.stop()
    }

    // ---- P1-04：页面拥有的历史读取不得跨连接代次自动补发 / 复用旧代次 ----

    @Test fun generationPinnedReadDoesNotCrossConnectionOrResend() = runBlocking {
        val dead = Peer("dead", answerReq = false, answerPing = false)
        val good = Peer("good")
        server.enqueue(MockResponse().withWebSocketUpgrade(dead))
        server.enqueue(MockResponse().withWebSocketUpgrade(good))
        val c = CoreClient(
            http, scope,
            credentials = { Credentials(server.url("/v1/ws").toString().replace("http", "ws"), "tok", "node-1", base = base()) },
            refreshAuth = { false }, seqStore = seq,
            pingIntervalMs = 60_000, pongTimeoutMs = 30_000,
            firstReplyMs = 50, firstProbeMs = 50,
            backoff = Backoff(initialMs = 50, maxMs = 200),
        )
        c.start()
        withTimeout(5_000) { c.state.first { it is ConnState.Connected } }
        val gen1 = c.generationFlow.value
        val err = runCatching {
            c.request("chat.history", timeoutMs = 10_000, retryOnDisconnect = false, expectedGeneration = gen1)
        }.exceptionOrNull()
        assertTrue(err is RpcException && (err as RpcException).code == "disconnected")
        withTimeout(5_000) { c.generationFlow.first { it > gen1 } }
        val gen2 = c.generationFlow.value
        // 新连接已建立：旧代次的页面读取必须被拒绝，不能把请求发到新连接上。
        val stale = runCatching {
            c.request("chat.history", timeoutMs = 5_000, waitConnectedMs = 5_000, retryOnDisconnect = false, expectedGeneration = gen1)
        }.exceptionOrNull()
        assertTrue(stale is RpcException && (stale as RpcException).code == "disconnected")
        delay(100)
        assertEquals("旧代次请求第一次在死连接上，换路后不得补发到新连接", 0, good.requests.count { it.str("method") == "chat.history" })
        val ok = c.request("chat.history", timeoutMs = 5_000, waitConnectedMs = 5_000, retryOnDisconnect = false, expectedGeneration = gen2)
        assertEquals("good", ok.str("from"))
        assertEquals(1, good.requests.count { it.str("method") == "chat.history" })
        assertEquals(1, dead.requests.count { it.str("method") == "chat.history" })
        c.stop()
    }

}

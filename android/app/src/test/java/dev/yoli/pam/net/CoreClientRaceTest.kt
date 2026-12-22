// CoreClient 的入口赛跑（happy eyeballs）：对两台 MockWebServer 跑真实 WS 帧。
// 首选入口慢 → 到点并发起下一条、先 hello_ok 的为准、输的取消；首选快 → 下一条从不打开；首选直接失败 → 下一条立刻起；
// 切网掐掉在途尝试不算入口坏。
package dev.yoli.pam.net

import dev.yoli.pam.proto.Backoff
import dev.yoli.pam.proto.FrameCodec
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
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

class CoreClientRaceTest {
    private lateinit var primary: MockWebServer
    private lateinit var other: MockWebServer
    private lateinit var scope: CoroutineScope
    private val http = OkHttpClient()
    private val seq = object : CoreClient.SeqStore { override var lastSeq: Long = 0 }

    /** 假 Core：[answer] 为 false 时收了 hello 也不回（握手卡住）；记录 hello 数和对端是否关了 */
    private class Peer(val answer: Boolean, val coreId: String = "heyi", val answerReq: Boolean = false) : WebSocketListener() {
        val hellos = AtomicInteger()
        @Volatile var lastHello: JsonObject? = null
        val gone = CountDownLatch(1)
        override fun onMessage(webSocket: WebSocket, text: String) {
            val o = FrameCodec.json.parseToJsonElement(text) as JsonObject
            when (o.str("type")) {
                "hello" -> {
                    hellos.incrementAndGet(); lastHello = o
                    if (answer) {
                        val auth = if (o.str("pairing_token") != null) ""","auth":{"access_token":"pat","refresh_token":"prt","owner_id":"o1","roster":[]}""" else ""
                        webSocket.send("""{"type":"hello_ok","core_id":"$coreId","seq":1$auth}""")
                    }
                }
                "ping" -> webSocket.send("""{"type":"pong"}""")
                "req" -> if (answerReq) webSocket.send("""{"type":"res","id":"${o.str("id")}","ok":true,"result":{}}""")
            }
        }
        override fun onClosing(webSocket: WebSocket, code: Int, reason: String) { webSocket.close(code, null); gone.countDown() }
        override fun onClosed(webSocket: WebSocket, code: Int, reason: String) { gone.countDown() }
        override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) { gone.countDown() }
    }

    @Before fun setUp() {
        primary = MockWebServer().also { it.start() }
        other = MockWebServer().also { it.start() }
        scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    }
    @After fun tearDown() {
        scope.cancel(); runCatching { primary.close() }; runCatching { other.close() }
    }

    private fun baseOf(s: MockWebServer) = AuthApi.normalize(s.url("/").toString())
    private fun credOf(s: MockWebServer, alt: Credentials? = null) =
        Credentials(s.url("/v1/ws").toString().replace("http", "ws"), "tok", "node-1", base = baseOf(s), alt = alt)

    private fun client(c: () -> Credentials, stats: RouteStats, raceDelayMs: Long = 300, helloTimeoutMs: Long = 20_000,
                       joinHelloTimeoutMs: Long = 20_000) = CoreClient(
        http, scope, credentials = { c() }, refreshAuth = { false }, seqStore = seq,
        backoff = Backoff(initialMs = 50, maxMs = 200), stats = stats, raceDelayMs = raceDelayMs, helloTimeoutMs = helloTimeoutMs,
        joinHelloTimeoutMs = joinHelloTimeoutMs,
    )

    @Test fun slowPrimaryLosesToTheAlternateAndIsClosed() = runBlocking {
        val slow = Peer(answer = false); val fast = Peer(answer = true)
        primary.enqueue(MockResponse().withWebSocketUpgrade(slow))
        other.enqueue(MockResponse().withWebSocketUpgrade(fast))
        val stats = RouteStats()
        val c = client({ credOf(primary, alt = credOf(other)) }, stats)
        val t0 = System.nanoTime()
        c.start()
        withTimeout(10_000) { c.state.first { it is ConnState.Connected } }
        val took = (System.nanoTime() - t0) / 1_000_000
        assertEquals(baseOf(other), c.connectedBase) // 先 hello_ok 的是下一条
        assertTrue("应在赛跑延迟（300 ms）之后才起下一条：$took ms", took >= 250)
        assertEquals(1, slow.hellos.get()); assertEquals(1, fast.hellos.get())
        assertTrue("输掉的首选入口要被取消", slow.gone.await(5, TimeUnit.SECONDS))
        assertEquals(baseOf(other), stats.lastGood()) // 赢的入口记进缓存
        c.stop()
    }

    @Test fun fastPrimaryNeverOpensTheAlternate() = runBlocking {
        val fast = Peer(answer = true)
        primary.enqueue(MockResponse().withWebSocketUpgrade(fast))
        val stats = RouteStats()
        val c = client({ credOf(primary, alt = credOf(other)) }, stats, raceDelayMs = 600)
        c.start()
        withTimeout(10_000) { c.state.first { it is ConnState.Connected } }
        delay(900) // 过了赛跑延迟
        assertEquals(baseOf(primary), c.connectedBase)
        assertEquals("首选已握手成功，下一条不该被打开", 0, other.requestCount)
        c.stop()
    }

    @Test fun primaryFailingFastStartsTheAlternateImmediately() = runBlocking {
        primary.enqueue(MockResponse().setResponseCode(500)) // 升级被拒
        val fast = Peer(answer = true)
        other.enqueue(MockResponse().withWebSocketUpgrade(fast))
        val stats = RouteStats()
        val c = client({ credOf(primary, alt = credOf(other)) }, stats, raceDelayMs = 60_000) // 赛跑延迟拉得很长：靠首选失败触发
        val t0 = System.nanoTime()
        c.start()
        withTimeout(10_000) { c.state.first { it is ConnState.Connected } }
        assertTrue("首选失败后下一条应立刻起，而不是等 60 s", (System.nanoTime() - t0) / 1_000_000 < 5_000)
        assertEquals(baseOf(other), c.connectedBase)
        // 首选这次握手不通记在它头上（连续两次降档）；赢的不记失败
        assertTrue(stats.failRate(baseOf(primary))!! > 0.0)
        assertEquals(0.0, stats.failRate(baseOf(other))!!, 0.0)
        c.stop()
    }

    @Test fun bothFailingIsOneFailedAttemptThenRetries() = runBlocking {
        primary.enqueue(MockResponse().setResponseCode(500))
        other.enqueue(MockResponse().setResponseCode(500))
        val ok = Peer(answer = true)
        primary.enqueue(MockResponse().withWebSocketUpgrade(ok)) // 退避后重来，这回首选通了
        val stats = RouteStats()
        val c = client({ credOf(primary, alt = credOf(other)) }, stats)
        c.start()
        withTimeout(10_000) { c.state.first { it is ConnState.Connected } }
        assertEquals(baseOf(primary), c.connectedBase)
        assertEquals(1, other.requestCount)
        c.stop()
    }

    @Test fun noAlternateBehavesAsBefore() = runBlocking {
        val fast = Peer(answer = true)
        primary.enqueue(MockResponse().withWebSocketUpgrade(fast))
        val c = client({ credOf(primary) }, RouteStats())
        c.start()
        withTimeout(10_000) { c.state.first { it is ConnState.Connected } }
        assertEquals(baseOf(primary), c.connectedBase)
        c.stop()
    }

    @Test fun helloTimeoutKillsAStuckAttemptAndAlternateStillWins() = runBlocking {
        val stuck = Peer(answer = false); val fast = Peer(answer = true)
        primary.enqueue(MockResponse().withWebSocketUpgrade(stuck))
        other.enqueue(MockResponse().withWebSocketUpgrade(fast))
        val c = client({ credOf(primary, alt = credOf(other)) }, RouteStats(), raceDelayMs = 60_000, helloTimeoutMs = 400)
        c.start()
        // 首选卡住、赛跑延迟又很长：400 ms 握手上限到点取消首选 → 它失败 → 下一条起来并连上
        withTimeout(10_000) { c.state.first { it is ConnState.Connected } }
        assertEquals(baseOf(other), c.connectedBase)
        c.stop()
    }

    // ── 扫码加入（一次性配对令牌）：不许并发第二条 hello（P1） ──
    // 令牌被先到的那条消费后，后到的那条必被 Core 判「已用过」；如果先赢的那条随后被取消 / 断开，onAuth 存下的就是作废的令牌。
    // 现在的约定：首选失败后仍可**顺序**顺延（preHelloFailed → startAlt），任何时刻只有一条 hello 带着令牌在途。

    private fun tokenCred(s: MockWebServer, alt: Credentials? = null) =
        credOf(s, alt = alt).copy(accessToken = "", pairingToken = "ppt_once", displayName = "手机")

    @Test fun pairingTokenNeverRacesTheAlternate() = runBlocking {
        val stuck = Peer(answer = false); val fast = Peer(answer = true)
        primary.enqueue(MockResponse().withWebSocketUpgrade(stuck))
        other.enqueue(MockResponse().withWebSocketUpgrade(fast))
        val c = client({ tokenCred(primary, alt = tokenCred(other)) }, RouteStats(), raceDelayMs = 200, joinHelloTimeoutMs = 2_000)
        c.beginJoin()
        c.start()
        delay(1_000) // 早已过了赛跑延迟（200 ms），首选还没 hello_ok
        // 传输层可以在 msg2 校验通过后就绪（不发凭据），但带一次性配对令牌的 hello(msg3) 同一时刻只能有一条在途。
        assertEquals("首选之外不得并发发送带配对令牌的 hello", 0, fast.hellos.get())
        assertEquals("首选这一刻仍只有一条 hello 在途", 1, stuck.hellos.get())
        // 首选到加入握手上限（2 000 ms）被取消后才**顺序**顺延到下一条
        withTimeout(10_000) { c.state.first { it is ConnState.Connected } }
        assertEquals(baseOf(other), c.connectedBase)
        assertEquals(1, fast.hellos.get())
        assertEquals("ppt_once", fast.lastHello!!.str("pairing_token"))
        c.stop()
    }

    @Test fun sameCredentialWithoutPairingTokenStillRacesAtTheRaceDelay() = runBlocking {
        // 同一组参数（raceDelayMs 200 / 首选一直不回 hello）：没有令牌就照旧赛跑，200 ms 后下一条起来并赢，不等握手上限
        val stuck = Peer(answer = false); val fast = Peer(answer = true)
        primary.enqueue(MockResponse().withWebSocketUpgrade(stuck))
        other.enqueue(MockResponse().withWebSocketUpgrade(fast))
        val c = client({ credOf(primary, alt = credOf(other)) }, RouteStats(), raceDelayMs = 200, helloTimeoutMs = 20_000)
        val t0 = System.nanoTime()
        c.start()
        withTimeout(10_000) { c.state.first { it is ConnState.Connected } }
        val took = (System.nanoTime() - t0) / 1_000_000
        assertTrue("无令牌时赛跑延迟到点就该起下一条（本次 $took ms，握手上限 20 s）", took < 1_400)
        assertEquals(baseOf(other), c.connectedBase)
        assertEquals(1, other.requestCount)
        c.stop()
    }

    @Test fun networkChangeAbortsTheStuckAttemptWithoutBlamingTheEntry() = runBlocking {
        val stuck = Peer(answer = false); val ok = Peer(answer = true)
        primary.enqueue(MockResponse().withWebSocketUpgrade(stuck))
        primary.enqueue(MockResponse().withWebSocketUpgrade(ok))
        val stats = RouteStats()
        val c = client({ credOf(primary, alt = credOf(other)) }, stats, raceDelayMs = 60_000)
        c.start()
        withTimeout(5_000) { while (stuck.hellos.get() == 0) delay(20) } // 首选已发出 hello、在等回音
        c.networkChanged() // 换了网络：旧网络上的尝试掐掉，立刻在新网络上再来
        withTimeout(10_000) { c.state.first { it is ConnState.Connected } }
        assertTrue(stuck.gone.await(5, TimeUnit.SECONDS))
        assertEquals(baseOf(primary), c.connectedBase)
        assertEquals("切网掐掉的尝试不能记成入口握手失败", 0.0, stats.failRate(baseOf(primary))!!, 0.0)
        assertEquals("切网后不该转去试下一条入口", 0, other.requestCount)
        assertNotNull(stats.lastGood())
        c.stop()
    }
    // ---- P1-03：请求 ID 生命周期 ----

    private fun connectionOf(c: CoreClient): Any? {
        val f = CoreClient::class.java.getDeclaredField("readyConnection").apply { isAccessible = true }
        return (f.get(c) as kotlinx.coroutines.flow.StateFlow<*>).value
    }

    private fun lateResponsesOf(conn: Any): Map<*, *> {
        val f = conn.javaClass.getDeclaredField("lateResponses").apply { isAccessible = true }
        return f.get(conn) as Map<*, *>
    }

    private fun pendingOf(conn: Any): Map<*, *> {
        val f = conn.javaClass.getDeclaredField("pending").apply { isAccessible = true }
        return f.get(conn) as Map<*, *>
    }

    @Test fun timedOutRequestsKeepOnlyBoundedLateRecords() = runBlocking {
        primary.enqueue(MockResponse().withWebSocketUpgrade(Peer(answer = true)))
        val c = client({ credOf(primary) }, RouteStats())
        c.start()
        withTimeout(5_000) { c.state.first { it is ConnState.Connected } }
        repeat(140) {
            val e = runCatching { c.request("feed.list", timeoutMs = 5, waitConnectedMs = 0) }.exceptionOrNull()
            assertTrue(e is RpcException)
        }
        val conn = connectionOf(c)!!
        val late = lateResponsesOf(conn)
        assertTrue("迟到响应记录必须有界（实际 ${late.size}）", late.size <= 128)
        assertTrue("超时前已发送的请求应进入迟到记录", late.isNotEmpty())
        // background.status（hello 后自动发）可能仍在 pending；刚才 140 个超时请求不能留在 pending。
        assertTrue("超时请求不得继续占着 pending", pendingOf(conn).size <= 1)
        c.stop()
    }

    @Test fun answeredRequestReleasesPendingAndLateTracking() = runBlocking {
        primary.enqueue(MockResponse().withWebSocketUpgrade(Peer(answer = true, answerReq = true)))
        val c = client({ credOf(primary) }, RouteStats())
        c.start()
        withTimeout(5_000) { c.state.first { it is ConnState.Connected } }
        c.request("feed.list", timeoutMs = 5_000)
        delay(150)
        val conn = connectionOf(c)!!
        assertTrue("成功响应后不得保留 pending：${pendingOf(conn).keys}", pendingOf(conn).isEmpty())
        assertTrue("成功响应后不得留下迟到记录", lateResponsesOf(conn).isEmpty())
        c.stop()
    }

}

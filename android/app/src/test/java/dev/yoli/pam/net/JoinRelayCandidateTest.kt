// 扫码加入候选：公共 relay 不走独立 health，直接真实 Noise WS；传输可并发就绪，但带配对令牌的 hello(msg3) 严格串行；
// auth 缺失 / 保存失败不发布 Connected；仅 health 超时才进入真实握手，明确失败不盲连。
package dev.yoli.pam.net

import com.google.crypto.tink.subtle.X25519
import dev.yoli.pam.net.Liveness.ProbeReason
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
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import okio.ByteString
import okio.ByteString.Companion.toByteString
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicLong

class JoinRelayCandidateTest {
    private lateinit var scope: CoroutineScope
    private val servers = ArrayList<MockWebServer>()
    private val http = OkHttpClient()
    private val seq = object : CoreClient.SeqStore { override var lastSeq: Long = 0 }

    private val authJson = """{"access_token":"pat","refresh_token":"prt","owner_id":"o1","roster":[]}"""
    private fun helloOk(coreId: String = "core", auth: Boolean = true) =
        """{"type":"hello_ok","core_id":"$coreId","seq":0${if (auth) ""","auth":$authJson""" else ""}}"""

    private fun server(dispatcher: Dispatcher? = null): MockWebServer {
        val s = MockWebServer()
        if (dispatcher != null) s.dispatcher = dispatcher
        s.start(); servers += s
        return s
    }

    private fun relayBase(n: String) = "https://relay-$n.example.net/h/abcdefghijklmnop"
    private fun ws(s: MockWebServer, path: String = "/v1/ws") = s.url(path).toString().replace("http", "ws")
    private fun candidate(base: String, wsUrl: String, kind: String, trusted: Boolean = false) =
        JoinCandidate(base, wsUrl, kind, kind, trusted)

    private class Peer(val answer: Boolean = true, val okFrame: String? = null) : WebSocketListener() {
        val hellos = CopyOnWriteArrayList<JsonObject>()
        @Volatile var ws: WebSocket? = null
        override fun onOpen(webSocket: WebSocket, response: Response) { ws = webSocket }
        override fun onMessage(webSocket: WebSocket, text: String) {
            val o = FrameCodec.json.parseToJsonElement(text) as JsonObject
            when (o.str("type")) {
                "ping" -> webSocket.send("""{"type":"pong"}""")
                "hello" -> {
                    hellos += o
                    if (answer) webSocket.send(okFrame ?: """{"type":"hello_ok","core_id":"ok","seq":0,"auth":{"access_token":"pat","refresh_token":"prt","owner_id":"o1","roster":[]}}""")
                }
            }
        }
    }

    private class NoiseCore(private val coreS: ByteArray, private val okFrame: String) : WebSocketListener() {
        val hs = NoiseXX.Handshake(false, coreS)
        @Volatile var tx: NoiseXX.CipherState? = null
        @Volatile var rx: NoiseXX.CipherState? = null
        @Volatile var step = 0
        @Volatile var helloText: String? = null
        @Volatile var error: Throwable? = null
        val done = CountDownLatch(1)
        override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
            try {
                val b = bytes.toByteArray()
                when (step++) {
                    0 -> { hs.read(b); webSocket.send(hs.write("{}".toByteArray()).toByteString()) }
                    1 -> {
                        val hello = hs.read(b)
                        helloText = String(hello, Charsets.UTF_8)
                        val (a, c) = hs.split(); tx = a; rx = c
                        webSocket.send(tx!!.encrypt(ByteArray(0), byteArrayOf(1) + okFrame.toByteArray()).toByteString())
                        done.countDown()
                    }
                    else -> {
                        val pt = rx!!.decrypt(ByteArray(0), b)
                        if (pt[0].toInt() and 1 == 0) return
                        val frame = FrameCodec.json.parseToJsonElement(String(pt, 1, pt.size - 1)) as JsonObject
                        when (frame.str("type")) {
                            "ping" -> {
                                val id = (frame["probe_id"] as? kotlinx.serialization.json.JsonPrimitive)?.content
                                val pong = if (id != null) """{"type":"pong","probe_id":$id}""" else """{"type":"pong"}"""
                                webSocket.send(tx!!.encrypt(ByteArray(0), byteArrayOf(1) + pong.toByteArray()).toByteString())
                            }
                            "req" -> {
                                val res = """{"type":"res","id":"${frame.str("id")}","ok":true,"result":{}}"""
                                webSocket.send(tx!!.encrypt(ByteArray(0), byteArrayOf(1) + res.toByteArray()).toByteString())
                            }
                        }
                    }
                }
            } catch (t: Throwable) { error = t; webSocket.cancel() }
        }
    }

    @Before fun setUp() { scope = CoroutineScope(SupervisorJob() + Dispatchers.IO) }
    @After fun tearDown() {
        scope.cancel()
        for (s in servers) runCatching { s.close() }
        servers.clear()
    }

    @Test fun relayCandidateSkipsIndependentHealthAndCompletesRealNoiseHandshake() = runBlocking {
        val coreS = X25519.generatePrivateKey()
        val pin = X25519.publicFromPrivate(coreS)
        val cores = CopyOnWriteArrayList<NoiseCore>()
        val srv = server(object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val core = NoiseCore(coreS, helloOk("noise-core"))
                cores += core
                assertEquals("/v1/noise", request.path)
                return MockResponse().withWebSocketUpgrade(core)
            }
        })
        val base = relayBase("n1")
        val wsUrl = ws(srv, "/v1/noise")
        val healthCalls = AtomicInteger(0)
        val authenticated = AtomicBoolean(false)
        val c = CoreClient(
            http, scope,
            credentials = {
                Credentials(
                    wsUrl = wsUrl, accessToken = "", nodeId = "node-1", pin = pin, base = base, route = "relay",
                    pairingToken = "ppt_once", displayName = "手机",
                    joinCandidates = listOf(candidate(base, wsUrl, "relay")),
                )
            },
            refreshAuth = { false }, seqStore = seq, backoff = Backoff(initialMs = 50, maxMs = 200),
            probeJoin = { healthCalls.incrementAndGet(); HealthProbeResult.Failed("relay must not call HTTP health") },
            joinRelayDelayMs = 20, joinDirectWaitMs = 30, joinTickMs = 5, joinHelloTimeoutMs = 3_000,
        )
        c.onAuth = { _, _ -> authenticated.set(true); true }
        c.beginJoin()
        c.start()
        withTimeout(5_000) { c.state.first { it is ConnState.Connected } }
        assertTrue("真实 Noise msg3 已完成且未触发独立 HTTP health", cores.single().done.await(2, java.util.concurrent.TimeUnit.SECONDS))
        assertEquals(0, healthCalls.get())
        assertEquals(1, srv.requestCount)
        assertTrue(authenticated.get())
        val hello = FrameCodec.json.parseToJsonElement(cores.single().helloText!!) as JsonObject
        assertEquals("hello", hello.str("type"))
        assertEquals("ppt_once", hello.str("pairing_token"))
        assertEquals("noise-core", (c.state.value as ConnState.Connected).coreId)
        assertEquals(null, cores.single().error)
        c.stop()
    }

    @Test fun multiplePreparedTransportsAllowOnlyOneRedeemingHello() = runBlocking {
        val a = Peer(); val b = Peer()
        val sa = server(object : Dispatcher() { override fun dispatch(request: RecordedRequest) = MockResponse().withWebSocketUpgrade(a) })
        val sb = server(object : Dispatcher() { override fun dispatch(request: RecordedRequest) = MockResponse().withWebSocketUpgrade(b) })
        val ba = relayBase("a"); val bb = relayBase("b")
        val plan = listOf(candidate(ba, ws(sa), "relay"), candidate(bb, ws(sb), "relay"))
        val authCalls = AtomicInteger(0)
        val c = CoreClient(
            http, scope,
            credentials = { Credentials(plan[0].wsUrl, "", "node-1", base = ba, route = "relay", pairingToken = "ppt_once", joinCandidates = plan) },
            refreshAuth = { false }, seqStore = seq, backoff = Backoff(initialMs = 50, maxMs = 200),
            joinRelayDelayMs = 10, joinDirectWaitMs = 20, joinTickMs = 5, joinHelloTimeoutMs = 3_000,
        )
        c.onAuth = { _, _ -> authCalls.incrementAndGet(); true }
        c.beginJoin(); c.start()
        withTimeout(5_000) { c.state.first { it is ConnState.Connected } }
        delay(150)
        assertEquals("两条传输都已准备，但只有获准的一条发送配对 hello", 1, a.hellos.size + b.hellos.size)
        assertEquals(1, authCalls.get())
        assertTrue("未获准的候选不应收到配对 hello", a.hellos.isEmpty() || b.hellos.isEmpty())
        assertEquals(1, sa.requestCount); assertEquals(1, sb.requestCount) // 两条真实传输都可并发准备
        c.stop()
    }

    @Test fun helloTimeoutFallsBackToNextPreparedCandidateStrictlySerially() = runBlocking {
        val a = Peer(answer = false); val b = Peer(answer = false)
        val sa = server(object : Dispatcher() { override fun dispatch(request: RecordedRequest) = MockResponse().withWebSocketUpgrade(a) })
        val sb = server(object : Dispatcher() { override fun dispatch(request: RecordedRequest) = MockResponse().withWebSocketUpgrade(b) })
        val ba = relayBase("fa"); val bb = relayBase("fb")
        val plan = listOf(candidate(ba, ws(sa), "relay"), candidate(bb, ws(sb), "relay"))
        val c = CoreClient(
            http, scope,
            credentials = { Credentials(plan[0].wsUrl, "", "node-1", base = ba, route = "relay", pairingToken = "ppt_once", joinCandidates = plan) },
            refreshAuth = { false }, seqStore = seq, backoff = Backoff(initialMs = 50, maxMs = 200),
            joinRelayDelayMs = 10, joinDirectWaitMs = 20, joinTickMs = 5, joinHelloTimeoutMs = 220,
            joinPreparedTtlMs = 5_000, joinRetryMs = 10_000,
        )
        c.beginJoin(); c.start()
        withTimeout(2_000) { while (a.hellos.size + b.hellos.size < 1) delay(5) }
        assertEquals("第一条 hello 超时前不得并发第二条", 1, a.hellos.size + b.hellos.size)
        withTimeout(3_000) { while (a.hellos.size + b.hellos.size < 2) delay(5) }
        assertEquals("超时后顺序顺延到下一条，各只发一次", 1, a.hellos.size)
        assertEquals(1, b.hellos.size)
        c.stop()
    }

    @Test fun directHealthSoftTimeoutEntersRealHandshakeWhileExplicitFailureDoesNot() = runBlocking {
        val okPeer = Peer()
        val srv = server(object : Dispatcher() { override fun dispatch(request: RecordedRequest) = MockResponse().withWebSocketUpgrade(okPeer) })
        val base = "http://192.168.1.50:18810"
        val probes = AtomicInteger(0)
        val c = CoreClient(
            http, scope,
            credentials = {
                Credentials(ws(srv), "", "node-1", base = base, route = "lan", pairingToken = "ppt_once",
                    joinCandidates = listOf(candidate(base, ws(srv), "lan")))
            },
            refreshAuth = { false }, seqStore = seq, backoff = Backoff(initialMs = 50, maxMs = 200),
            probeJoin = { probes.incrementAndGet(); HealthProbeResult.SoftTimeout() },
            joinTickMs = 5, joinHelloTimeoutMs = 2_000,
        )
        c.onAuth = { _, _ -> true }
        c.beginJoin(); c.start()
        withTimeout(5_000) { c.state.first { it is ConnState.Connected } }
        assertEquals(1, probes.get())
        assertEquals("ppt_once", okPeer.hellos.single().str("pairing_token"))
        c.stop()

        val untouched = server()
        val probes2 = AtomicInteger(0)
        val c2 = CoreClient(
            http, scope,
            credentials = {
                Credentials(ws(untouched), "", "node-1", base = base, route = "lan", pairingToken = "ppt_once",
                    joinCandidates = listOf(candidate(base, ws(untouched), "lan")))
            },
            refreshAuth = { false }, seqStore = seq, backoff = Backoff(initialMs = 50, maxMs = 200),
            probeJoin = { probes2.incrementAndGet(); HealthProbeResult.Failed(RouteDiag.DNS) },
            joinTickMs = 5, joinHelloTimeoutMs = 2_000, joinRetryMs = 60_000,
        )
        c2.beginJoin(); c2.start()
        withTimeout(2_000) { while (probes2.get() == 0) delay(5) }
        delay(150)
        assertEquals("明确 DNS 失败不进入真实握手盲连", 0, untouched.requestCount)
        assertFalse(c2.state.value is ConnState.Connected)
        c2.stop()
    }

    @Test fun missingAuthOrFailedAuthSaveNeverPublishesConnected() = runBlocking {
        for ((frame, saveOk, expectCall) in listOf(
            Triple(helloOk("x", auth = false), true, false),
            Triple(helloOk("x", auth = true), false, true),
        )) {
            val peer = Peer(okFrame = frame)
            val srv = server(object : Dispatcher() { override fun dispatch(request: RecordedRequest) = MockResponse().withWebSocketUpgrade(peer) })
            val base = relayBase("auth")
            val calls = AtomicInteger(0)
            val c = CoreClient(
                http, scope,
                credentials = { Credentials(ws(srv), "", "node-1", base = base, route = "relay", pairingToken = "ppt_once",
                    joinCandidates = listOf(candidate(base, ws(srv), "relay"))) },
                refreshAuth = { false }, seqStore = seq, backoff = Backoff(initialMs = 50, maxMs = 200),
                joinRelayDelayMs = 5, joinDirectWaitMs = 5, joinTickMs = 5, joinHelloTimeoutMs = 2_000,
            )
            if (saveOk) c.onAuth = { _, _ -> true } else c.onAuth = { _, _ -> calls.incrementAndGet(); false }
            c.beginJoin(); c.start()
            val st = withTimeout(5_000) { c.state.first { it is ConnState.JoinRejected } } as ConnState.JoinRejected
            assertEquals("auth_failed", st.code)
            assertEquals(1, peer.hellos.size)
            assertEquals(if (expectCall) 1 else 0, calls.get())
            assertFalse(c.state.value is ConnState.Connected)
            c.stop()
        }
    }

    @Test fun nodeTakenReplayPrefersPreviouslyVerifiedCandidateWithoutHealth() = runBlocking {
        val reject = Peer(okFrame = """{"type":"error","error":{"code":"node_taken","message":"busy"}}""")
        val accept = Peer()
        val srv = server(object : Dispatcher() {
            val n = AtomicInteger(0)
            override fun dispatch(request: RecordedRequest) =
                MockResponse().withWebSocketUpgrade(if (n.getAndIncrement() == 0) reject else accept)
        })
        val base = "http://192.168.1.51:18810"
        val probes = AtomicInteger(0)
        val round = AtomicInteger(0)
        lateinit var c: CoreClient
        c = CoreClient(
            http, scope,
            credentials = {
                val k = round.getAndIncrement()
                val trusted = c.joinTrustedBases().contains(base)
                Credentials(ws(srv), "", "node-${if (k == 0) "old" else "new"}", base = base, route = "lan", pairingToken = "ppt_once",
                    joinCandidates = listOf(candidate(base, ws(srv), "lan", trusted = trusted)))
            },
            refreshAuth = { false }, seqStore = seq, backoff = Backoff(initialMs = 50, maxMs = 200),
            probeJoin = { probes.incrementAndGet(); HealthProbeResult.SoftTimeout() },
            joinTickMs = 5, joinHelloTimeoutMs = 2_000, joinRetryMs = 50,
        )
        c.onAuth = { _, _ -> true }
        c.beginJoin(); c.start()
        val rejected = withTimeout(5_000) { c.state.first { it is ConnState.JoinRejected } } as ConnState.JoinRejected
        assertEquals("node_taken", rejected.code)
        assertTrue("真实 Noise/WS Open 已把入口记为本操作已验证候选", c.joinTrustedBases().contains(AuthApi.normalize(base)))
        assertEquals(1, probes.get())
        round.set(1)
        c.beginJoin(reset = false) // 自动换标识：保留 60 s 用户操作窗口与已验证候选
        c.reconnectNow(user = true)
        withTimeout(5_000) { c.state.first { it is ConnState.Connected } }
        assertEquals("已验证候选重放不再支付 health 探测", 1, probes.get())
        assertEquals("ppt_once", accept.hellos.single().str("pairing_token"))
        c.stop()
    }
    // ---- P1-02：凭据获取期间重新扫码 / 截止时刻提交 ----

    @Test fun rescanDuringCredentialFetchDiscardsOldLinkBeforeRedemption() = runBlocking {
        val peer = Peer()
        val srv = server(object : Dispatcher() { override fun dispatch(request: RecordedRequest) = MockResponse().withWebSocketUpgrade(peer) })
        val base = relayBase("swap")
        val entered = CountDownLatch(1)
        val release = CountDownLatch(1)
        val calls = AtomicInteger(0)
        val c = CoreClient(
            http, scope,
            credentials = {
                val n = calls.incrementAndGet()
                if (n == 1) {
                    entered.countDown()
                    release.await(5, TimeUnit.SECONDS)
                    Credentials(ws(srv), "", "node-old", base = base, route = "relay", pairingToken = "ppt_old",
                        joinCandidates = listOf(candidate(base, ws(srv), "relay")))
                } else {
                    Credentials(ws(srv), "", "node-new", base = base, route = "relay", pairingToken = "ppt_new",
                        joinCandidates = listOf(candidate(base, ws(srv), "relay")))
                }
            },
            refreshAuth = { false }, seqStore = seq, backoff = Backoff(initialMs = 50, maxMs = 200),
            joinRelayDelayMs = 5, joinDirectWaitMs = 5, joinTickMs = 5, joinHelloTimeoutMs = 3_000,
        )
        c.onAuth = { _, _ -> true }
        c.beginJoin()
        c.start()
        assertTrue(entered.await(5, TimeUnit.SECONDS))
        // 旧凭据还在获取中，用户重新扫码创建新加入操作。
        c.beginJoin(reset = true)
        release.countDown()
        withTimeout(5_000) { c.state.first { it is ConnState.Connected } }
        assertEquals("旧凭据结果作废后要用新操作重新取凭据", 2, calls.get())
        assertEquals("只有新链接发送了一次兑换 hello", 1, peer.hellos.size)
        assertEquals("ppt_new", peer.hellos.single().str("pairing_token"))
        assertEquals("node-new", peer.hellos.single().str("node_id"))
        c.stop()
    }

    @Test fun preparedCandidateHelloOkAtDeadlineDoesNotPersistOrConnect() = runBlocking {
        val helloSeen = CountDownLatch(1)
        val sendOk = CountDownLatch(1)
        val hellos = CopyOnWriteArrayList<JsonObject>()
        val peer = object : WebSocketListener() {
            @Volatile var ws: WebSocket? = null
            override fun onOpen(webSocket: WebSocket, response: Response) { ws = webSocket }
            override fun onMessage(webSocket: WebSocket, text: String) {
                val o = FrameCodec.json.parseToJsonElement(text) as JsonObject
                when (o.str("type")) {
                    "ping" -> webSocket.send("""{"type":"pong"}""")
                    "hello" -> {
                        hellos += o
                        helloSeen.countDown()
                        Thread {
                            sendOk.await(5, TimeUnit.SECONDS)
                            runCatching { webSocket.send(helloOk("late")) }
                        }.start()
                    }
                }
            }
        }
        val srv = server(object : Dispatcher() { override fun dispatch(request: RecordedRequest) = MockResponse().withWebSocketUpgrade(peer) })
        val base = relayBase("deadline")
        val now = AtomicLong(10_000L)
        val authCalls = AtomicInteger(0)
        val c = CoreClient(
            http, scope,
            credentials = { Credentials(ws(srv), "", "node-1", base = base, route = "relay", pairingToken = "ppt_once",
                joinCandidates = listOf(candidate(base, ws(srv), "relay"))) },
            refreshAuth = { false }, seqStore = seq, backoff = Backoff(initialMs = 50, maxMs = 200),
            joinRelayDelayMs = 5, joinDirectWaitMs = 5, joinTickMs = 5, joinHelloTimeoutMs = 5_000,
            joinWindowMs = 1_000, clock = { now.get() },
        )
        c.onAuth = { _, _ -> authCalls.incrementAndGet(); true }
        c.beginJoin()
        c.start()
        assertTrue("候选已准备并发出配对 hello", helloSeen.await(5, TimeUnit.SECONDS))
        assertEquals("ppt_once", hellos.single().str("pairing_token"))
        // 恰好到加入总期限时收到 hello_ok：不得写入认证、不得发布 Connected。
        now.set(10_000L + 1_000L)
        sendOk.countDown()
        withTimeout(5_000) { c.state.first { it is ConnState.Waiting } }
        assertFalse(c.state.value is ConnState.Connected)
        assertEquals("过期提交不得调用 onAuth", 0, authCalls.get())
        c.stop()
    }

}

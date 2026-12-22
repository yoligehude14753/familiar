// W22 回归：真实 OkHttp / MockWebServer / NoiseWebSocket / CoreClient 行为，不走只测 pick 的捷径。
// 覆盖公网明文入口的匿名探活 -> 固定公钥 Noise 握手 -> 加密请求；策略跳过与真实尝试分离；
// 4403 / 切网 / 用户重试 / 公网断线 / 慢局域网；备用握手与 CoreClient 在途备用入口同样受有效线路策略约束。
package dev.yoli.pam.net

import com.google.crypto.tink.subtle.X25519
import dev.yoli.pam.data.Session
import dev.yoli.pam.proto.Backoff
import dev.yoli.pam.ui.connIssueSkipped
import dev.yoli.pam.ui.connIssueTried
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import okhttp3.Dns
import okhttp3.OkHttpClient
import okhttp3.Request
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
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.net.InetAddress
import java.net.Proxy
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicReference

class Rc6ReviewConnectionTest {
    private val servers = CopyOnWriteArrayList<MockWebServer>()
    private val scopes = CopyOnWriteArrayList<CoroutineScope>()
    private val seq = object : CoreClient.SeqStore { override var lastSeq: Long = 0 }
    private val toLocal = object : Dns {
        override fun lookup(hostname: String) = listOf(InetAddress.getByName("127.0.0.1"))
    }

    private fun http(): OkHttpClient = OkHttpClient.Builder()
        .dns(toLocal)
        .proxy(Proxy.NO_PROXY)
        .addInterceptor(LanOnly.interceptor)
        .connectTimeout(5, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .build()

    private fun newScope() = CoroutineScope(SupervisorJob() + Dispatchers.IO).also { scopes += it }
    private fun track(server: MockWebServer) = server.also { servers += it }
    private fun base(host: String, port: Int) = "http://$host:$port"
    private fun kinds(public: String, lan: String) = mapOf(public to "public", lan to "lan")

    @Before fun fresh() {
        AuthApi.stats.clear()
        AuthApi.probeFail.clear()
        AuthApi.publicOnly = false
        AuthApi.debugPin = null
        AuthApi.known = emptyList()
        AuthApi.lastRefreshUnreachable = false
    }

    @After fun down() {
        scopes.forEach { it.cancel() }
        servers.forEach { runCatching { it.shutdown() } }
        AuthApi.stats.clear()
        AuthApi.probeFail.clear()
        AuthApi.known = emptyList()
    }

    /** 对端 Noise_XX 服务：解密 hello、回 hello_ok / error，并能回加密 ping / req。 */
    private class NoisePeer(
        private val serverS: ByteArray,
        private val coreId: String = "core",
        private val lanOnlyOnHello: Boolean = false,
    ) : WebSocketListener() {
        private val hs = NoiseXX.Handshake(false, serverS)
        private val sendLock = Any()
        @Volatile private var step = 0
        @Volatile private var tx: NoiseXX.CipherState? = null
        @Volatile private var rx: NoiseXX.CipherState? = null
        @Volatile var ws: WebSocket? = null
        val hellos = CopyOnWriteArrayList<String>()
        val helloLatch = CountDownLatch(1)
        val failure = AtomicReference<Throwable?>(null)

        override fun onOpen(webSocket: WebSocket, response: Response) { ws = webSocket }
        override fun onClosing(webSocket: WebSocket, code: Int, reason: String) { webSocket.close(code, null) }
        override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) { failure.compareAndSet(null, t) }
        override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
            try {
                val b = bytes.toByteArray()
                if (step == 0) {
                    hs.read(b)
                    step = 1
                    webSocket.send(hs.write("{}".toByteArray()).toByteString())
                    return
                }
                if (step == 1) {
                    val plain = hs.read(b)
                    step = 2
                    hellos += String(plain, Charsets.UTF_8)
                    val split = hs.split()
                    tx = split.first
                    rx = split.second
                    helloLatch.countDown()
                    if (lanOnlyOnHello) {
                        sendText("""{"type":"error","error":{"code":"lan_only","message":"lan only"}}""")
                        webSocket.close(4403, "lan_only")
                    } else {
                        sendText("""{"type":"hello_ok","core_id":"$coreId","seq":1}""")
                    }
                    return
                }
                val state = rx ?: return
                val pt = state.decrypt(ByteArray(0), b)
                if (pt.isEmpty() || (pt[0].toInt() and 4) != 0) return
                val o = runCatching { Json.parseToJsonElement(String(pt, 1, pt.size - 1, Charsets.UTF_8)) as? JsonObject }.getOrNull() ?: return
                val type = (o["type"] as? JsonPrimitive)?.content
                when (type) {
                    "ping" -> sendText("""{"type":"pong"}""")
                    "req" -> {
                        val id = (o["id"] as? JsonPrimitive)?.content.orEmpty()
                        sendText("""{"type":"res","id":"$id","ok":true,"result":{"from":"core"}}""")
                    }
                }
            } catch (t: Throwable) {
                failure.compareAndSet(null, t)
            }
        }

        fun sendText(text: String) = synchronized(sendLock) {
            val out = tx ?: error("Noise 尚未完成握手")
            val sock = ws ?: error("WebSocket 尚未打开")
            check(sock.send(out.encrypt(ByteArray(0), byteArrayOf(1) + text.toByteArray(Charsets.UTF_8)).toByteString()))
        }

        fun switchToLanOnly() {
            sendText("""{"type":"error","error":{"code":"lan_only","message":"lan only"}}""")
            ws?.close(4403, "lan_only")
        }
    }

    /** 同一台 Core 的一条测试入口：/v1/health 可切换健康状态，/v1/noise 升级成带固定公钥的 Noise 对端。 */
    private inner class TestCore(private val coreId: String, private val peerFactory: () -> NoisePeer) : Dispatcher() {
        val server = track(MockWebServer())
        val healthCalls = AtomicInteger()
        val wsCalls = AtomicInteger()
        val peers = CopyOnWriteArrayList<NoisePeer>()
        @Volatile var healthy = true

        init {
            server.dispatcher = this
            server.start()
        }

        override fun dispatch(request: RecordedRequest): MockResponse {
            if (request.headers["Upgrade"].equals("websocket", true)) {
                wsCalls.incrementAndGet()
                val peer = peerFactory().also { peers += it }
                return MockResponse().withWebSocketUpgrade(peer)
            }
            if (request.path.orEmpty().startsWith("/v1/health")) {
                healthCalls.incrementAndGet()
                return if (healthy) MockResponse().setBody("""{"ok":true,"role":"primary"}""")
                else MockResponse().setResponseCode(503).setBody("{}")
            }
            return MockResponse().setResponseCode(404)
        }

        fun base(host: String) = "http://$host:${server.port}"
    }

    /** 按 App.reach / Graph.credsOf 的同一组生产函数驱动 CoreClient（候选 / 恢复 / 探活 / 备用都走 RoutePolicy）。 */
    private inner class PlannedHarness(
        private val clientHttp: OkHttpClient,
        private val pin: ByteArray,
        initial: Session,
    ) {
        private val api = AuthApi(clientHttp)
        @Volatile var session: Session = initial
        val plans = CopyOnWriteArrayList<RoutePolicy.Candidates>()
        val choices = CopyOnWriteArrayList<RoutePolicy.Choice>()
        val pickCalls = AtomicInteger()

        suspend fun credentials(c: CoreClient): Credentials {
            val current = session
            val plan = RoutePolicy.collect(current.roster, emptyList(), current.coreUrl, noise = true, lanOnly = c.lanOnly)
            plans += plan
            val resume = c.takeResume { r ->
                RoutePolicy.canResume(r, plan) && !AuthApi.betterKnown(r, plan.own, current.rosterKinds, AuthApi.stats)
            }
            val choice = RoutePolicy.choose(
                session = current,
                candidates = plan,
                resume = resume,
                stats = AuthApi.stats,
                pick = { cands, map -> pickCalls.incrementAndGet(); api.pick(cands, map) },
                reasonOf = AuthApi::probeReason,
                blindRound = 0,
            )
            choices += choice
            if (choice !is RoutePolicy.Choice.Chosen) {
                throw java.io.IOException("no allowed route: ${(choice as RoutePolicy.Choice.Unreachable).issue}")
            }
            val selected = AuthApi.normalize(choice.base)
            if (selected != AuthApi.normalize(current.coreUrl)) session = current.copy(coreUrl = selected)
            val s = session
            val first = Credentials(
                AuthApi.wsUrl(selected, noise = true),
                s.accessToken,
                "node-1",
                pin,
                base = selected,
                route = AuthApi.routeOf(selected, s.rosterKinds),
            )
            return RoutePolicy.withAlternate(first, plan.all, s.rosterKinds, AuthApi.stats, c.lanOnly)
        }
    }

    private fun coreClient(clientHttp: OkHttpClient, clientScope: CoroutineScope, creds: suspend (CoreClient) -> Credentials): CoreClient {
        lateinit var c: CoreClient
        c = CoreClient(
            clientHttp,
            clientScope,
            credentials = { creds(c) },
            refreshAuth = { false },
            seqStore = seq,
            pingIntervalMs = 60_000,
            pongTimeoutMs = 2_000,
            backoff = Backoff(initialMs = 50, maxMs = 200),
            raceDelayMs = 60_000,
        )
        return c
    }

    @Test fun publicPlainNoiseEntryProbeEncryptedHandshakeAndEncryptedRequest() = runBlocking {
        val coreS = X25519.generatePrivateKey()
        val pin = X25519.publicFromPrivate(coreS)
        val peer = NoisePeer(coreS, coreId = "public-core")
        val server = track(MockWebServer().apply {
            enqueue(MockResponse().setBody("""{"ok":true,"role":"primary"}"""))
            enqueue(MockResponse().withWebSocketUpgrade(peer))
            start()
        })
        val pub = base("public.example.test", server.port)
        assertEquals("public.example.test", LanOnly.refusedHost(pub))
        assertTrue("公网明文域名也必须按真实出站规则归为 public", RoutePolicy.isPublic(pub))
        val captured = AtomicReference<Request?>()
        val clientHttp = OkHttpClient.Builder()
            .dns(toLocal)
            .proxy(Proxy.NO_PROXY)
            .addInterceptor(LanOnly.interceptor)
            .addInterceptor { chain ->
                val req = chain.request()
                if (req.url.encodedPath == "/v1/noise" && req.header("Upgrade") == "websocket") captured.set(req)
                chain.proceed(req)
            }
            .connectTimeout(5, TimeUnit.SECONDS)
            .readTimeout(0, TimeUnit.MILLISECONDS)
            .build()
        val api = AuthApi(clientHttp)
        assertEquals("匿名探活之后必须真的选中这条唯一入口", pub, api.pick(listOf(pub), mapOf(pub to "public")))
        assertNull(AuthApi.probeReason(pub))

        val clientScope = newScope()
        val c = coreClient(clientHttp, clientScope) {
            Credentials(AuthApi.wsUrl(pub, noise = true), "tok", "node-1", pin, base = pub, route = "public")
        }
        c.start()
        withTimeout(8_000) { c.state.first { it is ConnState.Connected } }
        assertEquals(pub, c.connectedBase)
        assertTrue("Noise 对端要收到解密后的 hello", peer.helloLatch.await(5, TimeUnit.SECONDS))
        assertTrue("hello 里的访问令牌必须在 Noise 加密通道内", peer.hellos.single().contains("\"access_token\":\"tok\""))
        val wsReq = captured.get()
        assertNotNull("真正的 Noise WebSocket 升级应带固定公钥标记", wsReq)
        assertTrue("真正升级形状才被放行", LanOnly.isPinnedNoiseUpgrade(wsReq!!))
        assertFalse("升级请求被加了凭据头就不算匿名 Noise 升级", LanOnly.isPinnedNoiseUpgrade(wsReq.newBuilder().header("Authorization", "Bearer t").build()))
        assertFalse("换个路径 / 带查询也不行", LanOnly.isPinnedNoiseUpgrade(wsReq.newBuilder().url(AuthApi.wsUrl(pub, true) + "?kind=bulk").build()))
        val result = c.request("core.status", timeoutMs = 5_000)
        assertEquals("core", (result["from"] as? JsonPrimitive)?.content)
        assertNull("加密握手 / 请求后服务端不应报错", peer.failure.get())
        c.stop()
    }

    @Test fun rawPublicNoiseUpgradeAndOrdinaryPlainRequestsStayRefused() = runBlocking {
        val server = track(MockWebServer().apply { start() })
        val pub = base("public.example.test", server.port)
        val clientHttp = http()
        val failed = AtomicReference<Throwable?>()
        val done = CountDownLatch(1)
        clientHttp.newWebSocket(
            Request.Builder().url(AuthApi.wsUrl(pub, noise = true)).build(),
            object : WebSocketListener() {
                override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) { failed.set(t); done.countDown() }
                override fun onOpen(webSocket: WebSocket, response: Response) { done.countDown() }
            },
        )
        assertTrue(done.await(5, TimeUnit.SECONDS))
        assertTrue("未经过 NoiseWebSocket 的原生 ws 升级必须被拦（实际 ${failed.get()}）", failed.get() is LanOnly.Refused)
        val auth = runCatching {
            clientHttp.newCall(Request.Builder().url(pub + "/v1/files").header("Authorization", "Bearer t").build()).execute()
        }.exceptionOrNull()
        assertTrue("普通带凭据明文公网请求仍须拒绝", auth is LanOnly.Refused)
        assertEquals("被拦请求一个都不许发出", 0, server.requestCount)

        // 手动拼出完全一样的 Upgrade 头但没有 NoiseWebSocket 标记，仍然不是例外。
        val wsShape = Request.Builder().url(AuthApi.wsUrl(pub, noise = true))
            .header("Upgrade", "websocket")
            .header("Connection", "Upgrade")
            .header("Sec-WebSocket-Key", "dGhlIHNhbXBsZSBub25jZQ==")
            .header("Sec-WebSocket-Version", "13")
            .build()
        assertFalse("没有固定公钥 Noise 标记的手工升级不放行", LanOnly.isPinnedNoiseUpgrade(wsShape))
        assertFalse(LanOnly.isPinnedNoiseUpgrade(wsShape.newBuilder().removeHeader("Upgrade").build()))
        assertFalse("普通 GET /v1/noise 不是升级", LanOnly.isPinnedNoiseUpgrade(Request.Builder().url(pub + "/v1/noise").get().build()))
    }

    @Test fun publicNoiseStillVerifiesPinnedKeyBeforeSendingHello() = runBlocking {
        val serverS = X25519.generatePrivateKey()
        val wrongPin = X25519.publicFromPrivate(X25519.generatePrivateKey())
        val peer = NoisePeer(serverS)
        val server = track(MockWebServer().apply {
            enqueue(MockResponse().withWebSocketUpgrade(peer))
            start()
        })
        val pub = base("public.example.test", server.port)
        val closedCode = AtomicInteger(-1)
        val closed = CountDownLatch(1)
        val failed = AtomicReference<Throwable?>()
        val sock = NoiseWebSocket(http(), AuthApi.wsUrl(pub, noise = true), wrongPin, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) { webSocket.send("""{"type":"hello"}""") }
            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) { closedCode.set(code); closed.countDown() }
            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) { failed.set(t); closed.countDown() }
        })
        assertTrue("pin 不匹配必须由 NoiseWebSocket 拒绝", closed.await(5, TimeUnit.SECONDS))
        assertEquals(NoiseXX.PIN_MISMATCH, closedCode.get())
        assertNull("pin 校验失败不应表现成普通网络错误", failed.get())
        assertTrue("公钥对不上时 msg3 / hello 绝不能发出去", peer.hellos.isEmpty())
        sock.cancel()
    }

    @Test fun slowLanStillBeatsFastPublicInsideLanWaitWindow() = runBlocking {
        val pubServer = track(MockWebServer().apply {
            enqueue(MockResponse().setBody("""{"ok":true}"""))
            start()
        })
        val lanServer = track(MockWebServer().apply {
            enqueue(MockResponse().setBody("""{"ok":true}""").setBodyDelay(350, TimeUnit.MILLISECONDS))
            start()
        })
        val pub = base("public.example.test", pubServer.port)
        val lan = base("lan-box.local", lanServer.port)
        val map = kinds(pub, lan)
        val session = Session(pub, "tok", "", 0, "", roster = listOf(pub, lan), rosterKinds = map)
        val clientHttp = http()
        val api = AuthApi(clientHttp)
        val plan = RoutePolicy.collect(session.roster, emptyList(), session.coreUrl, noise = true, lanOnly = false)
        val choice = RoutePolicy.choose(
            session = session,
            candidates = plan,
            resume = null,
            stats = AuthApi.stats,
            pick = { cands, k -> api.pick(cands, k) },
            reasonOf = AuthApi::probeReason,
        )
        assertTrue("慢但活着的局域网应在公网等待窗口内胜出：$choice", choice is RoutePolicy.Choice.Chosen)
        assertEquals(lan, (choice as RoutePolicy.Choice.Chosen).base)
        assertEquals(1, pubServer.requestCount)
        assertEquals(1, lanServer.requestCount)
    }

    @Test fun lanOnlySkipsPublicProbeAndSeparatesTriedFromSkipped() = runBlocking {
        val pubCore = TestCore("pub") { NoisePeer(X25519.generatePrivateKey()) }
        val lanCore = TestCore("lan") { NoisePeer(X25519.generatePrivateKey()) }
        lanCore.healthy = false
        val pub = pubCore.base("public.example.test")
        val lan = lanCore.base("lan-box.local")
        val map = kinds(pub, lan)
        val session = Session(pub, "tok", "", 0, "", roster = listOf(pub, lan), rosterKinds = map)
        val clientHttp = http()
        val api = AuthApi(clientHttp)
        val plan = RoutePolicy.collect(session.roster, emptyList(), session.coreUrl, noise = true, lanOnly = true)
        assertEquals(listOf(lan), plan.own)
        assertTrue(plan.extra.isEmpty())
        assertEquals(listOf(pub), plan.lanOnlySkipped)
        val choice = RoutePolicy.choose(
            session = session,
            candidates = plan,
            resume = pub,
            stats = AuthApi.stats,
            pick = { cands, k -> api.pick(cands, k) },
            reasonOf = AuthApi::probeReason,
        )
        assertTrue(choice is RoutePolicy.Choice.Unreachable)
        val issue = (choice as RoutePolicy.Choice.Unreachable).issue
        assertEquals("策略跳过不能被算进 tried", listOf(lan), issue.tried.map { it.url })
        assertEquals("http_503", issue.tried.single().reason)
        assertEquals("策略跳过只进 lanOnlySkipped", listOf(pub), issue.lanOnlySkipped)
        assertEquals(issue.tried, connIssueTried(issue))
        assertEquals(listOf(pub), connIssueSkipped(issue))
        assertEquals("公网入口连匿名探活都不许发", 0, pubCore.server.requestCount)
        assertEquals("只有局域网入口被试过", 1, lanCore.healthCalls.get())
        assertNull("跳过项不会进入盲连池", choice.blindBase)
        assertNull("lan_only 下备用握手也不能重新选公网", RoutePolicy.alternate(lan, session.roster, map, RouteStats(), true, true))
        val c = Credentials(AuthApi.wsUrl(lan, noise = true), "tok", "node-1", X25519.publicFromPrivate(X25519.generatePrivateKey()), base = lan, route = "lan")
        assertNull("withAlternate 必须过滤掉 lan_only 的公网备用", RoutePolicy.withAlternate(c, session.roster, map, RouteStats(), true).alt)
        assertEquals("正常非 lan_only 时仍保留同 Core 备用入口", pub, RoutePolicy.alternate(lan, session.roster, map, RouteStats(), false, true))
    }

    @Test fun publicDropResumesSameRouteWithoutReProbe() = runBlocking {
        val coreS = X25519.generatePrivateKey()
        val pin = X25519.publicFromPrivate(coreS)
        val peer1 = NoisePeer(coreS)
        val peer2 = NoisePeer(coreS)
        val server = track(MockWebServer().apply {
            enqueue(MockResponse().setBody("""{"ok":true,"role":"primary"}"""))
            enqueue(MockResponse().withWebSocketUpgrade(peer1))
            enqueue(MockResponse().withWebSocketUpgrade(peer2))
            start()
        })
        val pub = base("public.example.test", server.port)
        val map = mapOf(pub to "public")
        val session = Session(pub, "tok", "", 0, "", roster = listOf(pub), rosterKinds = map)
        val clientHttp = http()
        val harness = PlannedHarness(clientHttp, pin, session)
        val clientScope = newScope()
        val c = coreClient(clientHttp, clientScope) { harness.credentials(it) }
        c.start()
        withTimeout(8_000) { c.state.first { it is ConnState.Connected } }
        assertTrue(peer1.helloLatch.await(5, TimeUnit.SECONDS))
        assertNotNull(peer1.ws)
        peer1.ws!!.close(1012, "drop")
        assertTrue("公网断线正常重连应再次走到公网", peer2.helloLatch.await(8, TimeUnit.SECONDS))
        withTimeout(5_000) { c.state.first { it is ConnState.Connected } }
        assertEquals(pub, c.connectedBase)
        assertEquals("恢复原线路不该重新探活", 1, harness.pickCalls.get())
        val second = harness.choices[1] as RoutePolicy.Choice.Chosen
        assertTrue("第二轮走原线路直连", second.direct)
        assertEquals(pub, second.base)
        assertEquals("健康探活 1 次 + 公网握手 2 次", 3, server.requestCount)
        c.stop()
    }

    @Test fun lanOnly4403ReconnectUsesLanAndThenNetworkChangeCanUsePublicAgain() = runBlocking {
        val coreS = X25519.generatePrivateKey()
        val pin = X25519.publicFromPrivate(coreS)
        val pubCore = TestCore("pub") { NoisePeer(coreS, "pub") }
        val lanCore = TestCore("lan") { NoisePeer(coreS, "lan") }
        lanCore.healthy = false // 初始只有公网这条能走；收到 4403 后局域网才可用
        val pub = pubCore.base("public.example.test")
        val lan = lanCore.base("lan-box.local")
        val map = kinds(pub, lan)
        val session = Session(pub, "tok", "", 0, "", roster = listOf(pub, lan), rosterKinds = map)
        val clientHttp = http()
        val harness = PlannedHarness(clientHttp, pin, session)
        val clientScope = newScope()
        val c = coreClient(clientHttp, clientScope) { harness.credentials(it) }
        c.start()
        withTimeout(8_000) { c.state.first { it is ConnState.Connected } }
        assertEquals("plans=${harness.plans} choices=${harness.choices} pubHealth=${pubCore.healthCalls} lanHealth=${lanCore.healthCalls} pubWs=${pubCore.wsCalls} lanWs=${lanCore.wsCalls}", pub, c.connectedBase)
        assertEquals(1, pubCore.wsCalls.get())

        val pubPeer = pubCore.peers.single()
        assertTrue(pubPeer.helloLatch.await(5, TimeUnit.SECONDS))
        lanCore.healthy = true // 4403 之后局域网可用：下一轮必须只走 LAN
        pubPeer.switchToLanOnly()
        withTimeout(5_000) { while (!c.lanOnly) delay(20) }
        withTimeout(8_000) { c.state.first { it is ConnState.Connected && c.connectedBase == lan } }
        assertTrue(c.lanOnly)
        assertEquals("4403 重试不再探公网", 1, pubCore.healthCalls.get())
        assertEquals("4403 重试不再连公网", 1, pubCore.wsCalls.get())
        assertEquals("4403 重试的握手由 LAN 完成", 1, lanCore.wsCalls.get())
        val after4403 = harness.plans.last()
        assertEquals(listOf(lan), after4403.own)
        assertEquals(listOf(pub), after4403.lanOnlySkipped)
        assertTrue("重试诊断里不把公网混进 tried", harness.choices.drop(1).all { it is RoutePolicy.Choice.Chosen })
        assertTrue("重试凭据无公网备用", harness.choices[1] is RoutePolicy.Choice.Chosen)
        c.switchTo(pub)
        delay(250)
        assertEquals("lan_only 时主动切入口也跳过公网", lan, c.connectedBase)
        assertEquals(1, pubCore.wsCalls.get())

        // 切网：清掉 lan_only；现在局域网不可用、公网恢复，允许重新用公网。
        lanCore.healthy = false
        AuthApi.stats.clear() // 生产 CoreService 在默认网络变化时先清上一条网络的质量 / lastGood
        c.networkChanged()
        withTimeout(8_000) { c.state.first { it is ConnState.Connected && c.connectedBase == pub } }
        assertFalse(c.lanOnly)
        assertEquals(2, pubCore.wsCalls.get())
        assertTrue(harness.plans.last().all.contains(pub))
        c.stop()
    }

    @Test fun activeRetryAfter4403ClearsLanOnlyAndReallowsPublic() = runBlocking {
        val coreS = X25519.generatePrivateKey()
        val pin = X25519.publicFromPrivate(coreS)
        val pubCore = TestCore("pub") { NoisePeer(coreS, "pub") }
        val lanCore = TestCore("lan") { NoisePeer(coreS, "lan") }
        lanCore.healthy = false
        val pub = pubCore.base("public.example.test")
        val lan = lanCore.base("lan-box.local")
        val map = kinds(pub, lan)
        val session = Session(pub, "tok", "", 0, "", roster = listOf(pub, lan), rosterKinds = map)
        val clientHttp = http()
        val harness = PlannedHarness(clientHttp, pin, session)
        val clientScope = newScope()
        val c = coreClient(clientHttp, clientScope) { harness.credentials(it) }
        c.start()
        withTimeout(8_000) { c.state.first { it is ConnState.Connected } }
        assertEquals(pub, c.connectedBase)
        val pubPeer = pubCore.peers.single()
        assertTrue(pubPeer.helloLatch.await(5, TimeUnit.SECONDS))
        pubPeer.switchToLanOnly()
        withTimeout(5_000) { while (!c.lanOnly) delay(20) }
        withTimeout(5_000) { c.state.first { it !is ConnState.Connected } }
        c.reconnectNow(user = true)
        withTimeout(8_000) { c.state.first { it is ConnState.Connected && c.connectedBase == pub } }
        assertFalse(c.lanOnly)
        assertEquals("用户重试后允许重新走公网", 2, pubCore.wsCalls.get())
        c.stop()
    }

    @Test fun stalePublicAlternateIsNotStartedAfterInFlightLanOnly() = runBlocking {
        val coreS = X25519.generatePrivateKey()
        val pin = X25519.publicFromPrivate(coreS)
        val pubCore = TestCore("pub") { NoisePeer(coreS, "pub", lanOnlyOnHello = true) }
        val altCore = TestCore("alt") { NoisePeer(coreS, "alt") }
        val pub = pubCore.base("public.example.test")
        val alt = altCore.base("alt.example.test")
        val clientHttp = http()
        var calls = 0
        val clientScope = newScope()
        val c = coreClient(clientHttp, clientScope) { cl ->
            calls++
            if (calls > 1) throw java.io.IOException("stop after first failure")
            val first = Credentials(AuthApi.wsUrl(pub, true), "tok", "node-1", pin, base = pub, route = "public")
            first.copy(alt = Credentials(AuthApi.wsUrl(alt, true), "tok", "node-1", pin, base = alt, route = "public"))
        }
        c.start()
        withTimeout(5_000) { while (!c.lanOnly) delay(20) }
        delay(400)
        assertEquals("握手被 4403 拒时，已在凭据里的公网备用入口也必须被拦", 0, altCore.server.requestCount)
        assertEquals(1, pubCore.wsCalls.get())
        c.stop()
    }
}

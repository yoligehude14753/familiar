// 端上登录确认卡、已移除整屏的判断（T-367）：登录被 Core 拒成 device_removed 时抛 DeviceRemovedException（设备页 / 整屏显示「已从 Familiar 移除」+「重新连接」），
// 「重新连接」带 rejoin；公网入口不免登录时回 401，端上按「需要加入链接」处理。用 MockWebServer 当 Core。
package dev.yoli.pam.net

import com.google.crypto.tink.subtle.X25519
import dev.yoli.pam.refreshOrLogin
import dev.yoli.pam.proto.Backoff
import dev.yoli.pam.proto.FrameCodec
import dev.yoli.pam.proto.str
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.JsonObject
import okhttp3.Dns
import okhttp3.OkHttpClient
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okio.ByteString
import okio.ByteString.Companion.toByteString
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test
import java.net.InetAddress

class LoginFlowTest {
    private lateinit var core: MockWebServer
    private val api = AuthApi(OkHttpClient())
    private val auth = """{"access_token":"pat","refresh_token":"prt","expires_in":3600,"owner_id":"o1","roster":[]}"""
    private fun url() = core.url("/").toString().trimEnd('/')
    private fun reply(code: Int, body: String) = core.enqueue(MockResponse().setResponseCode(code).setBody(body))

    /** 把测试域名解析到本机：让「公网明文」地址能真连到 MockWebServer。
     *  LanOnly 不查 DNS（按主机名 / IP 字面量判公网 / 私网），所以地址在规则里仍是「明文发往公网」，测的就是那条路径。
     *  OkHttp 对 IP 字面量不走自定义 Dns，所以 fixture 用非本地域名而不用 8.8.8.8。 */
    private val toLocal = object : Dns {
        override fun lookup(hostname: String) = listOf(InetAddress.getByName("127.0.0.1"))
    }
    private fun lanOnlyClient() = OkHttpClient.Builder().proxy(java.net.Proxy.NO_PROXY).dns(toLocal).addInterceptor(LanOnly.interceptor).build()
    private fun publicPlain() = "http://public.example.test:" + core.port

    @Before fun up() { core = MockWebServer().apply { start() } }
    @After fun down() { core.shutdown() }

    @Test fun removedDeviceGetsRemovedNotRetry() = runBlocking {
        reply(403, """{"error":{"code":"device_removed"}}""")
        try { api.login(url(), "android-x", "手机"); fail("应抛 DeviceRemovedException") } catch (_: DeviceRemovedException) {}
    }

    @Test fun rejoinCarriesFlagAndReturnsSession() = runBlocking {
        reply(200, auth)
        val s = api.login(url(), "android-x", "手机", rejoin = true)
        assertEquals("pat", s.accessToken)
        assertTrue(core.takeRequest().body.readUtf8().contains("\"rejoin\":true"))
        reply(200, auth)
        api.login(url(), "android-x", "手机")
        assertTrue("平常登录不带 rejoin:true", !core.takeRequest().body.readUtf8().contains("\"rejoin\":true"))
    }

    @Test fun publicEntryNeedsApprovalIsAuthException() = runBlocking {
        reply(401, """{"error":"unauthorized"}""")
        try { api.login(url(), "android-x", "手机"); fail() } catch (e: AuthException) { assertEquals(401, e.status) }
    }

    // ---- 公网明文入口（http://公网IP:端口）：匿名探活放行，带凭据的照旧拒 ----
    // 来由：LanOnly.interceptor 以前不看请求带不带凭据，一律拒明文公网；AuthApi.healthy 的探活（GET /v1/health、无任何凭据）
    // 于是抛 Refused → RouteDiag.reasonOf 落到 UNREACHABLE → 界面把一条能用的公网明文入口报成「网络不通」，
    // 而且 EntryRace.blindPick 还会把它当「说不清」拿去盲连，白等一次握手。

    @Test fun publicPlainHttpHealthProbeIsNotReportedAsOffline() = runBlocking {
        AuthApi.stats.clear()
        AuthApi.probeFail.clear()
        core.enqueue(MockResponse().setBody("""{"ok":true}"""))
        val pub = publicPlain()
        assertEquals("这条地址在规则里就是公网明文", "public.example.test", LanOnly.refusedHost(pub))
        val picked = AuthApi(lanOnlyClient()).pick(listOf(pub))
        assertEquals("匿名探活不该被 LanOnly 拦掉，这条入口要能被选中", pub, picked)
        assertNull("探通了就不该留失败原因", AuthApi.probeReason(pub))
        assertNotEquals("绝不许记成「网络不通」", RouteDiag.UNREACHABLE, AuthApi.probeReason(pub))
    }

    @Test fun publicPlainHttpNeverSendsCredentials() = runBlocking {
        // authBases 会先找同一台 Core 的 https 公网入口（AuthApi.known）：清掉，别让别的用例留下的地址把这条用例带偏
        val savedKnown = AuthApi.known
        AuthApi.known = emptyList()
        val pub = publicPlain()
        val e = try { runCatching { AuthApi(lanOnlyClient()).login(pub, "android-x", "手机") }.exceptionOrNull() }
        finally { AuthApi.known = savedKnown } // 全局状态用完放回去，别影响同 JVM 的其它用例
        assertTrue("带凭据的明文公网请求必须失败（现抛 ${e?.javaClass?.simpleName}）", e is java.io.IOException)
        assertTrue("说的是「别用明文」而不是随便一个网络错：${e?.message}",
            e?.message?.contains("refused") == true || e?.message?.contains("plain http://") == true)
        assertEquals("一个请求都不许发出去：令牌不出手机", 0, core.requestCount)
    }

    // ---- 扫码加入被 Core 终态拒绝（node_taken）：停在 ConnState.JoinRejected，不进退避重试（P0-2）----
    // hello 帧之后 Core 先回一条 error(node_taken)、紧接着 4401 关连接：以前后者把前者折叠成 AuthFailed，界面说「链接已失效或已用过」。

    /** 假 Core：收到 hello 就回一条 error(code)，稍后 4401 关连接（同真实 Core：先错误帧后关，端上不许把前者折叠成 AuthFailed）；ping 照常回 pong */
    private class RejectingCore(private val code: String, private val message: String) : WebSocketListener() {
        lateinit var ws: WebSocket
        override fun onOpen(webSocket: WebSocket, response: Response) { ws = webSocket }
        override fun onMessage(webSocket: WebSocket, text: String) {
            val o = FrameCodec.json.parseToJsonElement(text) as JsonObject
            when (o.str("type")) {
                "hello" -> {
                    ws.send("""{"type":"error","error":{"code":"$code","message":"$message"}}""")
                    Thread { Thread.sleep(20); runCatching { ws.close(4401, "unauthorized") } }.start()
                }
                "ping" -> ws.send("""{"type":"pong"}""")
            }
        }
    }

    private val testSeq = object : CoreClient.SeqStore {
        override var lastSeq: Long = 0
        override var epoch: String? = null
    }

    @Test fun joinRejectedNodeTakenDoesNotRetry() = runBlocking {
        val fake = RejectingCore("node_taken", "this device id still holds a slot")
        core.enqueue(MockResponse().withWebSocketUpgrade(fake))
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        val client = CoreClient(
            OkHttpClient(), scope,
            credentials = {
                Credentials(core.url("/v1/ws").toString().replace("http", "ws"), "", "node-1", pin = null,
                    base = "http://core.test:18810", pairingToken = "ppt_once", displayName = "手机")
            },
            refreshAuth = { false }, seqStore = testSeq,
            backoff = Backoff(initialMs = 50, maxMs = 200), // 退避下限压到 50ms：真重试了，400ms 内一定会再发一次握手
        )
        client.beginJoin()
        client.start()
        val st = withTimeout(5_000) { client.state.first { it is ConnState.JoinRejected } } as ConnState.JoinRejected
        assertEquals("错误码要原样带出来（界面据此说「这台设备还占着名额」）", "node_taken", st.code)
        delay(400)
        assertEquals("终态码不重试：只该握手一次", 1, core.requestCount)
        assertTrue("要停在 JoinRejected，不许退回 Connected / Idle", client.state.value is ConnState.JoinRejected)
        client.stop()
        scope.cancel()
    }

    // 白名单之外的码（too_many / 将来新码）不是终态：只说明这条入口这次不可用，走可重试路径。
    // 以前 isTerminalCode 里放的是 node_taken / bad_request，其它码全被折叠成 AuthFailed / Closed(4401)，
    // 一条入口被拒就把整次加入判死；现在终态只认契约那 5 个码。
    @Test fun joinWithNonWhitelistedCodeIsNotTerminalAndRetries() = runBlocking {
        core.enqueue(MockResponse().withWebSocketUpgrade(RejectingCore("too_many", "this core already holds too many pairing sessions")))
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        val client = CoreClient(
            OkHttpClient(), scope,
            credentials = {
                Credentials(core.url("/v1/ws").toString().replace("http", "ws"), "", "node-1", pin = null,
                    base = "http://core.test:18810", pairingToken = "ppt_once", displayName = "手机")
            },
            refreshAuth = { false }, seqStore = testSeq,
            backoff = Backoff(initialMs = 50, maxMs = 200),
        )
        client.beginJoin()
        client.start()
        // 错误帧 → 关门 → 记一次「这条入口没连上」→ 按加入窗口换入口再试：全程不许停在 JoinRejected
        delay(600)
        assertTrue("too_many 不在白名单里：不许停在 JoinRejected 把整次加入判死", client.state.value !is ConnState.JoinRejected)
        assertTrue("重试窗口里还要继续连（不是 Idle 就说明循环还在跑）", client.state.value !is ConnState.Idle)
        client.stop()
        scope.cancel()
    }

    @Test fun loginWithNodeTakenIsAnAuthFailureAndIsNotRetried() = runBlocking {
        // HTTP 登录这一路拿到的 node_taken（Core 的错误体是 {"error":{"code":"node_taken","message":…}}，见 core/src/pam/entry/http_common.py）：
        // 该抛 AuthException(409)、不当成 device_removed、也不重试。错误码本身由 hello 的 error 帧那条路保真带出来（上面那个用例），
        // 因为 AuthApi.post 只读 error 的扁平写法，对象写法里的 code 目前落成 "HTTP 409"——那是 AuthApi 的事，不在本次改动范围。
        reply(409, """{"error":{"code":"node_taken","message":"this device id still holds a slot"}}""")
        try { api.login(url(), "android-x", "手机"); fail("node_taken 应抛 AuthException") }
        catch (e: DeviceRemovedException) { fail("node_taken 不是 device_removed") }
        catch (e: AuthException) { assertEquals(409, e.status) }
        assertEquals("登录不重试：只该发一次请求", 1, core.requestCount)
    }

    // ---- 401 / 403 分流（规范 §2.2 契约 A，与 web/src/lib/http.ts 同一份码表）：登录这一路 ----

    @Test fun login403AuthzCodeIsAuthZNotRelogin() = runBlocking {
        // 403（AuthZ）：认得出这台设备，只是这件事不归它做 → 抛 AuthZException（就地提示），不是 AuthException（401 的重新配对）
        reply(403, """{"error":{"code":"fence_denied","message":"这个项目不在你的共享范围内"}}""")
        try { api.login(url(), "android-x", "手机"); fail("403 应抛 AuthZException") } catch (e: AuthZException) {
            assertEquals(403, e.status)
            // 文案由界面层的 authzText(code) 取（单测里没有 Context，tr() 返回空串）；这里只认码原样带出来
            assertEquals("fence_denied", e.code)
        }
        // 403 不是 device_removed，也不是「先去拿加入链接」
        assertTrue("403 授权失败不是登录失效", !ApiError.joinRequired(403))
    }

    @Test fun login401TokenExpiredIsAuthN() = runBlocking {
        reply(401, """{"error":{"code":"token_expired","message":"登录已失效"}}""")
        try { api.login(url(), "android-x", "手机"); fail("401 应抛 AuthException（AuthN）") } catch (e: AuthException) {
            assertEquals(401, e.status)
        }
        assertTrue("401 才是「先去电脑拿加入链接」", ApiError.joinRequired(401))
    }

    @Test fun login503WithoutCodeIsOtherNotAuthN() = runBlocking {
        // 无 code 的 503：对面坏了 / 正在重启。分类器判 Other —— 它不是登录失效，所以在已登录的请求上不清会话（一次 Core 重启不踢人）；
        // 只有「先去电脑拿加入链接」这一路（autoLogin / rejoin）把 503 当「入口还没准备好」用，那是既有语义（joinRequired）。
        reply(503, "<html><body>503 Service Unavailable</body></html>")
        try { api.login(url(), "android-x", "手机"); fail("503 应抛 AuthException") } catch (e: AuthException) {
            assertEquals(503, e.status)
        }
        assertEquals("无 code 的 5xx 不属于登录问题", ApiFailure.Other, ApiError.classify(503))
        assertFalse("它不是 AuthN：已登录的请求遇到 503 不许清会话", ApiError.isAuthN(503))
        assertTrue("登录这一路仍按既有语义「去电脑拿加入链接」", ApiError.joinRequired(503))
        assertEquals("503 不重试：只该发一次请求", 1, core.requestCount)
    }

    // ---- 401 / 403 分流：握手这一路（WS error 帧 / HTTP 升级被拒）----

    /** 握手被 403 的错误帧拒：绝不 refreshAuth（那是重新登录）、不进 AuthFailed，只就地提示一次 */
    @Test fun authzErrorFrameOnlyNoticesAndNeverRelogins() = runBlocking {
        core.enqueue(MockResponse().withWebSocketUpgrade(RejectingCore("fence_denied", "这个项目不在你的共享范围内")))
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        var refreshed = 0
        val noticed = java.util.concurrent.CopyOnWriteArrayList<String?>()
        val client = CoreClient(
            OkHttpClient(), scope,
            credentials = {
                Credentials(core.url("/v1/ws").toString().replace("http", "ws"), "pat", "node-1", pin = null,
                    base = "http://core.test:18810", displayName = "手机")
            },
            refreshAuth = { refreshed++; false }, seqStore = testSeq,
            backoff = Backoff(initialMs = 50, maxMs = 200),
        )
        client.onAuthZ = { code -> noticed.add(code) }
        client.start()
        delay(600)
        assertEquals("403 绝不许触发重新登录（refreshAuth）", 0, refreshed)
        assertTrue("403 要就地提示一次，码原样带到界面", noticed.contains("fence_denied"))
        assertTrue("403 不许停在 AuthFailed（界面会当成要重新配对）", client.state.value !is ConnState.AuthFailed)
        client.stop()
        scope.cancel()
    }
    // ---- P0-01：普通连接认证失败必须走真实结果，不能被强转成普通 Dropped ----

    /** 收到 hello 只回一个 WS close（不预先发送结构化错误帧）。 */
    private class ClosingCore(private val code: Int) : WebSocketListener() {
        override fun onMessage(webSocket: WebSocket, text: String) {
            val o = FrameCodec.json.parseToJsonElement(text) as JsonObject
            if (o.str("type") == "hello") webSocket.close(code, "unauthorized")
        }
    }

    private fun plainConnectedCore() = object : WebSocketListener() {
        override fun onClosing(webSocket: WebSocket, code: Int, reason: String) { webSocket.close(code, null) }
        override fun onMessage(webSocket: WebSocket, text: String) {
            val o = FrameCodec.json.parseToJsonElement(text) as JsonObject
            when (o.str("type")) {
                "hello" -> webSocket.send("""{"type":"hello_ok","core_id":"core-1","seq":1}""")
                "ping" -> webSocket.send("""{"type":"pong"}""")
            }
        }
    }

    private fun runClient(
        pin: ByteArray? = null, path: String = "/v1/ws",
        refresh: suspend () -> Boolean = { false },
        onAuthZ: ((String?) -> Unit)? = null,
    ): Triple<CoreClient, CoroutineScope, java.util.concurrent.atomic.AtomicInteger> {
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        val refreshed = java.util.concurrent.atomic.AtomicInteger(0)
        val client = CoreClient(
            OkHttpClient(), scope,
            credentials = {
                Credentials(core.url(path).toString().replace("http", "ws"), "tok", "node-1", pin = pin,
                    base = "http://core.test:18810")
            },
            refreshAuth = { refreshed.incrementAndGet(); refresh() }, seqStore = testSeq,
            backoff = Backoff(initialMs = 500, maxMs = 500),
        )
        onAuthZ?.let { client.onAuthZ = it }
        return Triple(client, scope, refreshed)
    }

    @Test fun ordinaryWsClose440140011008IsAuthRejectedAndRefreshes() = runBlocking {
        for (code in listOf(4401, 4001, 1008)) {
            core.enqueue(MockResponse().withWebSocketUpgrade(ClosingCore(code)))
            val (client, scope, refreshed) = runClient()
            client.start()
            withTimeout(5_000) { client.state.first { it is ConnState.AuthFailed } }
            assertEquals("close $code 要进入一次刷新流程", 1, refreshed.get())
            assertEquals("close $code 不是公钥变化", false, client.lastRejection?.coreChanged)
            client.stop(); scope.cancel()
        }
    }

    @Test fun http401UpgradeRefreshesAndRecovers() = runBlocking {
        core.enqueue(MockResponse().setResponseCode(401))
        core.enqueue(MockResponse().withWebSocketUpgrade(plainConnectedCore()))
        val (client, scope, refreshed) = runClient(refresh = { true })
        client.start()
        withTimeout(5_000) { client.state.first { it is ConnState.Connected } }
        assertEquals("401 必须走刷新而不是被当作普通网络断开", 1, refreshed.get())
        client.stop(); scope.cancel()
    }

    @Volatile private var tokens = "old-access" to "old-refresh"
    @Volatile private var pairing: String? = null
    private val resolutions = java.util.concurrent.atomic.AtomicInteger()

    private suspend fun withSessionClient(
        refresh: suspend () -> Boolean,
        check: suspend (CoreClient) -> Unit,
    ) {
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        val client = CoreClient(
            OkHttpClient(), scope,
            credentials = {
                resolutions.incrementAndGet()
                Credentials(AuthApi.wsUrl(url()), if (pairing == null) tokens.first else "", "node-1",
                    base = url(), pairingToken = pairing)
            },
            refreshAuth = refresh, seqStore = testSeq, sessionTokens = { tokens },
            backoff = Backoff(initialMs = 100, maxMs = 200, firstImmediate = false),
        )
        try {
            client.start()
            withTimeout(5_000) { check(client) }
        } finally {
            client.stop()
            scope.cancel()
        }
    }

    private suspend fun renew(): Boolean {
        val s = refreshOrLogin(
            refresh = { api.refresh(url(), tokens.second, "node-1") },
            login = { api.login(url(), "node-1", "手机") },
        )
        tokens = s.accessToken to s.refreshToken
        return true
    }

    @Test fun double401WaitsThroughWakeupsUntilSessionChanges() = runBlocking {
        core.enqueue(MockResponse().withWebSocketUpgrade(ClosingCore(4401)))
        reply(401, """{"error":"unknown"}""")
        reply(401, """{"error":"unauthorized"}""")
        val hello = CompletableDeferred<String?>()
        core.enqueue(MockResponse().withWebSocketUpgrade(object : WebSocketListener() {
            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) { webSocket.close(code, null) }
            override fun onMessage(webSocket: WebSocket, text: String) {
                hello.complete((FrameCodec.json.parseToJsonElement(text) as JsonObject).str("access_token"))
                webSocket.send("""{"type":"hello_ok","core_id":"new","seq":1}""")
            }
        }))
        withSessionClient(::renew) { client ->
            val required = ConnState.AuthFailed("join_required")
            client.state.first { it == required }
            assertEquals(listOf("/v1/ws", "/v1/auth/refresh", "/v1/auth/login"),
                List(3) { core.takeRequest().path })
            assertNull(client.offline.value)
            client.probeNow()
            client.forceReconnect()
            client.reconnectNow(user = true)
            delay(450)
            assertEquals(required, client.state.value)
            assertEquals(1, resolutions.get())
            assertEquals(3, core.requestCount)
            assertEquals("old-access" to "old-refresh", tokens)
            tokens = "new-access" to "new-refresh"
            client.reconnectNow()
            client.state.first { it == ConnState.Connected("new") }
            assertEquals("new-access", hello.await())
            assertEquals(4, core.requestCount)
            assertNull(client.lastRejection)
        }
    }

    @Test fun joinRequiredAllowsNewPairingWithoutDiscardingOldSession() = runBlocking {
        reply(401, "")
        val sent = CompletableDeferred<String?>()
        core.enqueue(MockResponse().withWebSocketUpgrade(object : WebSocketListener() {
            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) { webSocket.close(code, null) }
            override fun onMessage(webSocket: WebSocket, text: String) {
                sent.complete((FrameCodec.json.parseToJsonElement(text) as JsonObject).str("pairing_token"))
                webSocket.send("""{"type":"hello_ok","core_id":"paired","seq":1,"auth":$auth}""")
            }
        }))
        withSessionClient({ throw JoinRequiredException() }) { client ->
            client.state.first { it == ConnState.AuthFailed("join_required") }
            client.onAuth = { a, _ ->
                tokens = a.str("access_token")!! to a.str("refresh_token")!!
                pairing = null
                true
            }
            client.beginJoin { pairing = "once" }
            client.reconnectNow(user = true)
            client.state.first { it == ConnState.Connected("paired") }
            assertEquals("once", sent.await())
            assertEquals("pat" to "prt", tokens)
            assertEquals(2, core.requestCount)
        }
    }

    @Test fun lateJoinRequiredCannotBlockNewSession() = runBlocking {
        reply(401, "")
        core.enqueue(MockResponse().withWebSocketUpgrade(plainConnectedCore()))
        val entered = CompletableDeferred<Unit>()
        val release = CompletableDeferred<Unit>()
        val staleNotice = CompletableDeferred<Unit>()
        withSessionClient({
            entered.complete(Unit)
            release.await()
            throw JoinRequiredException()
        }) { client ->
            entered.await()
            client.onJoinRequired = { staleNotice.complete(Unit) }
            tokens = "old-access" to "rotated-refresh"
            client.rejoin()
            release.complete(Unit)
            client.state.first { it is ConnState.Connected }
            assertEquals(2, core.requestCount)
            assertFalse(staleNotice.isCompleted)
        }
    }

    @Test fun rejectedPairingCannotRefreshTheHaltedSession() = runBlocking {
        reply(401, "")
        reply(401, "")
        core.enqueue(MockResponse().withWebSocketUpgrade(ClosingCore(4401)))
        val refreshes = java.util.concurrent.atomic.AtomicInteger()
        withSessionClient({
            refreshes.incrementAndGet()
            throw AuthException(401, "unauthorized")
        }) { client ->
            client.state.first { it == ConnState.AuthFailed("join_required") }
            for (link in listOf("first", "second")) {
                client.beginJoin { pairing = link }
                val op = client.joinOperationId
                client.reconnectNow(user = true)
                val rejected = client.state.first { it is ConnState.JoinRejected && it.operationId == op }
                assertEquals("unauthorized", (rejected as ConnState.JoinRejected).code)
                client.endJoin(op) { pairing = null }
            }
            client.reconnectNow()
            client.state.first { it == ConnState.AuthFailed("join_required") }
            assertEquals(1, refreshes.get())
            assertEquals(3, core.requestCount)
        }
    }

    @Test fun initial503KeepsJoinEntryAndRetries() = runBlocking {
        reply(503, "restarting")
        reply(200, auth)
        core.enqueue(MockResponse().withWebSocketUpgrade(plainConnectedCore()))
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        val client = CoreClient(
            OkHttpClient(), scope,
            credentials = {
                val s = refreshOrLogin({ null }) { api.login(url(), "node-1", "手机") }
                Credentials(AuthApi.wsUrl(url()), s.accessToken, "node-1")
            },
            refreshAuth = { error("未登录时不应刷新") }, seqStore = testSeq,
            backoff = Backoff(initialMs = 100, firstImmediate = false),
        )
        try {
            client.start()
            withTimeout(5_000) {
                client.state.first { it == ConnState.AuthFailed("join_required") }
                client.state.first { it is ConnState.Connected }
            }
            assertEquals(3, core.requestCount)
        } finally {
            client.stop()
            scope.cancel()
        }
    }

    @Test fun refresh503AndLogin503BackOffWithoutRequiringJoin() = runBlocking {
        reply(401, "")
        reply(503, "unavailable")
        reply(401, "")
        reply(401, """{"error":"revoked"}""")
        reply(503, "restarting")
        core.enqueue(MockResponse().withWebSocketUpgrade(plainConnectedCore()))
        withSessionClient(::renew) { client ->
            val first = client.state.first { it is ConnState.Waiting } as ConnState.Waiting
            assertEquals(100L, first.delayMs)
            val second = client.state.first { it is ConnState.Waiting && it.attempt == 2 } as ConnState.Waiting
            assertEquals(200L, second.delayMs)
            client.state.first { it is ConnState.Connected }
            assertEquals(6, core.requestCount)
            assertEquals(listOf("/v1/ws", "/v1/auth/refresh", "/v1/ws", "/v1/auth/refresh", "/v1/auth/login", "/v1/ws"),
                List(6) { core.takeRequest().path })
        }
    }

    @Test fun timeoutRetriesWithoutCallingLogin() = runBlocking {
        reply(401, "")
        core.enqueue(MockResponse().withWebSocketUpgrade(plainConnectedCore()))
        withSessionClient({
            refreshOrLogin(
                refresh = { throw java.net.SocketTimeoutException() },
                login = { error("刷新超时不应触发免登录") },
            )
            true
        }) { client ->
            val waiting = client.state.first { it is ConnState.Waiting } as ConnState.Waiting
            assertEquals(100L, waiting.delayMs)
            client.state.first { it is ConnState.Connected }
            assertEquals(2, core.requestCount)
        }
    }

    @Test fun refresh403NeverAttemptsLogin() = runBlocking {
        reply(403, """{"error":{"code":"fence_denied"}}""")
        try { renew(); fail("403 不应变成重新加入") } catch (e: AuthZException) {
            assertEquals("fence_denied", e.code)
        }
        assertEquals(1, core.requestCount)
    }

    @Test fun http403UpgradeOnlyNoticesAuthzAndNeverRefreshes() = runBlocking {
        core.enqueue(MockResponse().setResponseCode(403))
        val noticed = java.util.concurrent.CountDownLatch(1)
        val (client, scope, refreshed) = runClient(onAuthZ = { noticed.countDown() })
        client.start()
        assertTrue("403 要就地提示一次", noticed.await(5, java.util.concurrent.TimeUnit.SECONDS))
        assertEquals("403 绝不许刷新令牌", 0, refreshed.get())
        assertFalse("403 不许停在 AuthFailed", client.state.value is ConnState.AuthFailed)
        client.stop(); scope.cancel()
    }

    @Test fun noisePinMismatchIsAuthRejectedCoreChangedAndNeverSendsMsg3() = runBlocking {
        val expectedPin = X25519.publicFromPrivate(X25519.generatePrivateKey())
        val actualCoreS = X25519.generatePrivateKey()
        val received = java.util.concurrent.atomic.AtomicInteger(0)
        core.enqueue(MockResponse().withWebSocketUpgrade(object : WebSocketListener() {
            val hs = NoiseXX.Handshake(false, actualCoreS)
            var step = 0
            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) { webSocket.close(code, null) }
            override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                received.incrementAndGet()
                val b = bytes.toByteArray()
                when (step++) {
                    0 -> { hs.read(b); webSocket.send(hs.write("{}".toByteArray()).toByteString()) }
                    else -> Unit // 公钥不匹配时不应再收到 msg3
                }
            }
        }))
        val (client, scope, refreshed) = runClient(pin = expectedPin, path = "/v1/noise")
        client.start()
        withTimeout(5_000) { client.state.first { it is ConnState.AuthFailed } }
        assertEquals(1, refreshed.get())
        assertEquals("公钥不匹配要保留 coreChanged", true, client.lastRejection?.coreChanged)
        assertEquals("不匹配时不得发送 msg3（令牌不出去）", 1, received.get())
        client.stop(); scope.cancel()
    }

}

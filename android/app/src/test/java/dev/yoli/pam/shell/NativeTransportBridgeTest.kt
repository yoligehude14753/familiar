// Contract v1 native transport bridge tests: ticketed/structured replies, HTTP/WS streaming pushes,
// event replay buffer, auth session push (no refresh_token), and strict logout purge ack.
package dev.yoli.pam.shell

import dev.yoli.pam.net.RpcException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

class NativeTransportBridgeTest {
    private class FakeHost : TransportHost {
        override val nodeId = "android-test"
        override val displayName = "Test Phone"
        var session: JsonObject? = null
        var saveResult: JsonObject = ShellContract.ok()
        var savedSession: JsonObject? = null
        var savedCustom: JsonObject? = null
        var applySavedSession = false
        var currentHelloPayload: JsonObject? = null
        var clearFlags: JsonObject = buildJsonObject {
            put("transport", true); put("session", true); put("device_secret", true); put("tunnel", true)
        }
        var clearCalls = 0
        var startCalls = 0
        var stopReason: String? = null
        var status: JsonObject = buildJsonObject {
            put("state", "connected"); put("coreId", "core-1"); put("via", "http://192.168.1.5:18810")
            put("via_relay", false); put("uses_relay_http", false); put("http_base", "http://192.168.1.5:18810"); put("seq", 1)
        }
        var rpcResult: JsonObject = buildJsonObject { put("answer", 42) }
        var rpcError: Throwable? = null
        var rpcMethod: String? = null
        var rpcParams: JsonObject? = null
        var httpResult = HttpResult(200, mapOf("Content-Type" to "text/plain"), "hello".toByteArray())
        var httpMethod: String? = null
        var httpPath: String? = null
        var httpHeaders: Map<String, String> = emptyMap()
        var httpAuth: String? = null
        var httpBody: ByteArray? = null
        var httpError: Throwable? = null
        var binaryBytes: ByteArray? = null
        var wsOpenHandler: ((String) -> Unit)? = null
        var wsMessageHandler: ((String?, ByteArray?) -> Unit)? = null
        var wsCloseHandler: ((Int, String) -> Unit)? = null
        var wsErrorHandler: ((String, String) -> Unit)? = null
        var wsPath: String? = null
        var wsProtocols: List<String> = emptyList()
        var wsSent: ByteArray? = null
        var wsSentText: Boolean? = null
        var wsClosed: Pair<Int?, String?>? = null
        var onEvent: ((JsonObject) -> Unit)? = null
        var onState: ((JsonObject) -> Unit)? = null
        var onHello: ((JsonObject) -> Unit)? = null
        var onSession: ((JsonObject?) -> Unit)? = null
        var ticketPath: String? = null
        var ticket: String? = "ticket-123"
        var downloadPath: String? = null
        var downloadHeaders: Map<String, String> = emptyMap()
        var downloadResult: JsonObject = buildJsonObject { put("ok", true); put("path", "/tmp/f"); put("mime", "text/plain") }
        var observed = false
        var authPending = false
        var authBlock: CompletableDeferred<Unit>? = null
        var authStarted: CompletableDeferred<Unit>? = null
        var coreAllowed = false

        override fun sessionSnapshot(): JsonObject? = session
        override fun saveSession(session: JsonObject, customEntry: JsonObject?): JsonObject {
            savedSession = session; savedCustom = customEntry
            if (applySavedSession) this.session = session
            return saveResult
        }
        override suspend fun clearSession(): JsonObject { clearCalls++; return clearFlags }
        override fun startTransport(session: JsonObject, lastSeq: Long?, role: String?): JsonObject { startCalls++; return ShellContract.ok() }
        override fun stopTransport(reason: String): JsonObject { stopReason = reason; return ShellContract.ok() }
        override fun statusSnapshot(): JsonObject = status
        override fun currentHello(): JsonObject? = currentHelloPayload
        override suspend fun rpc(method: String, params: JsonObject, timeoutMs: Long?): JsonObject {
            rpcMethod = method; rpcParams = params
            rpcError?.let { throw it }
            return rpcResult
        }
        override suspend fun httpRequest(method: String, path: String, headers: Map<String, String>, auth: String, body: ByteArray?, timeoutMs: Long?): HttpResult {
            httpMethod = method; httpPath = path; httpHeaders = headers; httpAuth = auth; httpBody = body
            httpError?.let { throw it }
            return httpResult
        }
        override fun sendBinary(bytes: ByteArray): Boolean { binaryBytes = bytes; return true }
        override fun openWs(id: String, path: String, protocols: List<String>, onOpen: (String) -> Unit, onMessage: (String?, ByteArray?) -> Unit, onClose: (Int, String) -> Unit, onError: (String, String) -> Unit): Boolean {
            wsPath = path; wsProtocols = protocols
            wsOpenHandler = onOpen; wsMessageHandler = onMessage; wsCloseHandler = onClose; wsErrorHandler = onError
            return true
        }
        override fun wsSend(id: String, bytes: ByteArray?, text: Boolean): Boolean {
            wsSent = bytes; wsSentText = text; return true
        }
        override fun wsClose(id: String, code: Int?, reason: String?) {
            wsClosed = code to reason; wsCloseHandler?.invoke(code ?: 1000, reason.orEmpty())
        }
        override suspend fun authLogin(base: String, nodeId: String?, displayName: String?, deviceFamily: String?, bound: String?): JsonObject {
            authStarted?.complete(Unit)
            authBlock?.await()
            val s = ShellContract.nativeSessionJson(base, nodeId ?: this.nodeId, "tok-login")
            return if (authPending) JsonObject(s + ("__pending_auth" to JsonPrimitive(true))) else s
        }
        override suspend fun authDevice(secret: String, base: String?, nodeId: String?, displayName: String?, bound: String?): JsonObject =
            ShellContract.nativeSessionJson(base ?: "http://core", nodeId ?: this.nodeId, "tok-device")
        override suspend fun authRefresh(): JsonObject = ShellContract.nativeSessionJson("http://core", nodeId, "tok-refresh")
        override suspend fun authJoin(link: String, nodeId: String?, displayName: String?, platform: String?): JsonObject =
            ShellContract.nativeSessionJson("http://join", nodeId ?: this.nodeId, "tok-join")
        override fun authCancel(id: String?) {}
        override fun observe(scope: CoroutineScope, onEvent: (JsonObject) -> Unit, onState: (JsonObject) -> Unit, onHello: (JsonObject) -> Unit, onSession: (JsonObject?) -> Unit) {
            observed = true
            this.onEvent = onEvent; this.onState = onState; this.onHello = onHello; this.onSession = onSession
        }
        override suspend fun mintFileTicket(path: String): String? { ticketPath = path; return ticket }
        override suspend fun downloadFile(path: String, name: String, key: String, headers: Map<String, String>, onProgress: (Int) -> Unit): JsonObject {
            downloadPath = path; downloadHeaders = headers
            onProgress(50); onProgress(100)
            return downloadResult
        }
        override fun isCoreUrl(url: String): Boolean = coreAllowed
    }

    private val host = FakeHost()
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val pushes = LinkedBlockingQueue<String>()
    private val bridge = NativeTransportBridge(host, scope, { pushes.add(it) }, bootCacheClearer = { true })

    @After fun tearDown() { scope.cancel() }

    private fun frame(json: String): JsonObject = ShellContract.parse(json)!!
    private fun pushFrames(): List<JsonObject> {
        val out = ArrayList<JsonObject>()
        while (true) {
            val s = pushes.poll() ?: break
            out.add(frame(s))
        }
        return out
    }
    private fun awaitPush(channel: String, timeoutMs: Long = 3_000): JsonObject {
        val end = System.currentTimeMillis() + timeoutMs
        val skipped = ArrayList<JsonObject>()
        try {
            while (System.currentTimeMillis() < end) {
                val s = pushes.poll(50, TimeUnit.MILLISECONDS) ?: continue
                val f = frame(s)
                if (f.jStr("channel") == channel) return f
                skipped.add(f)
            }
            error("timeout waiting for push $channel")
        } finally {
            // 把其它帧放回去，避免后续断言丢帧（测试顺序内简单重放）
            skipped.forEach { pushes.offer(it.toString()) }
        }
    }

    @Test fun contractEnvelopeAndCapabilities() {
        assertEquals(1, ShellContract.PROTOCOL)
        assertEquals("android", ShellContract.PLATFORM)
        assertTrue(ShellContract.CAPABILITIES.containsAll(listOf("native_transport", "node_projects", "files", "own_machine_ssh", "device_verify", "native_notify")))
        val all = ShellContract.NATIVE_TYPES
        for (t in listOf(
            "transport.start", "transport.stop", "transport.status", "transport.rpc", "transport.cancel",
            "transport.http.open", "transport.http.chunk", "transport.http.end", "transport.http.ack", "transport.http.cancel",
            "transport.binary", "transport.ws.open", "transport.ws.send", "transport.ws.close",
            "transport.auth.login", "transport.auth.device", "transport.auth.refresh", "transport.auth.join", "transport.auth.cancel",
            "session.save", "session.clear", "node.projects.get", "ownmachine.ssh.engine_plan",
        )) assertTrue("missing $t", t in all)
        val d = ShellContract.transportDescriptor()
        assertEquals(1, d.jLong("protocol")?.toInt())
        assertEquals("native", d.jStr("mode"))
        assertEquals(listOf("login", "device", "refresh", "join"), d.jArr("auth")!!.jStrings())
        assertEquals(true, d.jBool("relay_tunnel"))
        val err = ShellContract.error("timeout", "慢", "raw")
        assertEquals(false, err.jBool("ok"))
        assertEquals("timeout", err.jObj("error")!!.jStr("code"))
        assertTrue(host.observed)
    }

    @Test fun sessionSaveAndClearAck() = runBlocking {
        val saved = ShellContract.nativeSessionJson("http://core", "n1", "tok", hostId = "h1")
        val saveReply = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject { put("type", "session.save"); put("session", saved) }) { saveReply.complete(it as JsonObject) }
        val sr = withTimeout(2000) { saveReply.await() }
        assertEquals(true, sr.jBool("ok"))
        assertTrue(sr.jLong("generation")!! >= 1L)
        assertEquals("tok", host.savedSession!!.jStr("access_token"))

        val clearReply = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject { put("type", "session.clear"); put("scope", "local"); put("clear_boot_cache", true) }) {
            clearReply.complete(it as JsonObject)
        }
        val cr = withTimeout(3000) { clearReply.await() }
        assertEquals(true, cr.jBool("ok"))
        assertEquals(1, host.clearCalls)
        val cleared = cr.jObj("cleared")!!
        for (k in listOf("transport", "session", "device_secret", "tunnel", "boot_cache")) assertEquals("cleared.$k", true, cleared.jBool(k))
        assertTrue(cr.jLong("generation")!! > sr.jLong("generation")!!)
        // 清空后推送 transport.session null
        val push = awaitPush("transport.session")
        assertTrue(push["data"]!!.toString() == "null")
    }

    @Test fun sessionClearRequiresAllFlagsAndReportsBootCache() = runBlocking {
        host.clearFlags = buildJsonObject {
            put("transport", true); put("session", false); put("device_secret", true); put("tunnel", true)
        }
        val reply = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject { put("type", "session.clear"); put("scope", "local") }) { reply.complete(it as JsonObject) }
        val r = withTimeout(3000) { reply.await() }
        assertEquals(false, r.jBool("ok"))
        assertEquals("clear_failed", r.jObj("error")!!.jStr("code"))
        assertEquals(true, r.jBool("retryable"))

        host.clearFlags = buildJsonObject {
            put("transport", true); put("session", true); put("device_secret", true); put("tunnel", true)
        }
        val bridge2 = NativeTransportBridge(host, scope, { pushes.add(it) }, bootCacheClearer = { false })
        val reply2 = CompletableDeferred<JsonObject>()
        bridge2.handleMessage(buildJsonObject { put("type", "session.clear"); put("scope", "local"); put("clear_boot_cache", true) }) {
            reply2.complete(it as JsonObject)
        }
        val r2 = withTimeout(3000) { reply2.await() }
        assertEquals(true, r2.jBool("ok"))
        assertEquals(false, r2.jObj("cleared")!!.jBool("boot_cache"))
    }

    @Test fun statusAndRpcSuccessAndStructuredError() = runBlocking {
        val stReply = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject { put("type", "transport.status") }) { stReply.complete(it as JsonObject) }
        val st = withTimeout(2000) { stReply.await() }
        assertEquals(true, st.jBool("ok"))
        assertEquals("connected", st.jStr("state"))
        assertEquals("native", st.jStr("mode"))
        assertEquals(1, st.jLong("transport_protocol")?.toInt())
        assertEquals("http://192.168.1.5:18810", st.jStr("http_base"))

        val rpcReply = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject {
            put("type", "transport.rpc"); put("id", "r1"); put("method", "models.list"); put("params", buildJsonObject {}); put("timeout_ms", 5000)
        }) { rpcReply.complete(it as JsonObject) }
        val rpc = withTimeout(2000) { rpcReply.await() }
        assertEquals(true, rpc.jBool("ok"))
        assertEquals("42", rpc.jObj("result")!!["answer"].toString())
        assertEquals("models.list", host.rpcMethod)

        host.rpcError = RpcException("timeout", "slow", "超时")
        val errReply = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject {
            put("type", "transport.rpc"); put("id", "r2"); put("method", "chat.stream"); put("params", buildJsonObject {})
        }) { errReply.complete(it as JsonObject) }
        val err = withTimeout(2000) { errReply.await() }
        assertEquals(false, err.jBool("ok"))
        assertEquals("timeout", err.jObj("error")!!.jStr("code"))
        assertEquals("slow", err.jObj("error")!!.jStr("raw"))
    }

    @Test fun eventReplayBufferAndPushFrames() = runBlocking {
        pushFrames()
        val events = (1..3).map { i ->
            buildJsonObject { put("event", "ev$i"); put("payload", buildJsonObject {}); put("seq", i.toLong()); put("ts_ms", i.toLong()) }
        }
        events.forEach { host.onEvent!!.invoke(it) }
        val live = pushFrames().filter { it.jStr("channel") == "transport.event" }
        assertEquals(3, live.size)

        val startReply = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject {
            put("type", "transport.start")
            put("session", ShellContract.nativeSessionJson("http://core", "n1", "tok"))
            put("last_seq", 1L)
        }) { startReply.complete(it as JsonObject) }
        assertEquals(true, withTimeout(2000) { startReply.await() }.jBool("ok"))
        assertEquals(1, host.startCalls)
        val replay = pushFrames().filter { it.jStr("channel") == "transport.event" }
        assertEquals(listOf(2L, 3L), replay.map { it.jObj("data")!!.jLong("seq") })

        // session push strips refresh_token / device_secret
        val s = ShellContract.nativeSessionJson("http://core", "n1", "tok").let {
            JsonObject(it + ("refresh_token" to JsonPrimitive("rt")) + ("device_secret" to JsonPrimitive("pds")))
        }
        host.onSession!!.invoke(s)
        val sf = awaitPush("transport.session")
        assertNull(sf.jObj("data")!!.jStr("refresh_token"))
        assertNull(sf.jObj("data")!!.jStr("device_secret"))
        assertEquals("tok", sf.jObj("data")!!.jStr("access_token"))
    }

    @Test fun httpNoneAndChunkedStreamPushDataEnd() = runBlocking {
        host.httpResult = HttpResult(200, mapOf("Content-Type" to "text/plain"), "hello".toByteArray())
        val openReply = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject {
            put("type", "transport.http.open"); put("id", "h1"); put("method", "GET"); put("path", "/v1/health"); put("auth", "none"); put("body_mode", "none")
        }) { openReply.complete(it as JsonObject) }
        val or = withTimeout(2000) { openReply.await() }
        assertEquals(true, or.jBool("ok"))
        val data = awaitPush("transport.http.data")
        val d = data.jObj("data")!!
        assertEquals("transport.http.data", d.jStr("type"))
        assertEquals("h1", d.jStr("id"))
        assertEquals("hello", String(NativeTransportBridge.decodeBase64(d.jStr("data_base64")!!)!!))
        val end = awaitPush("transport.http.end")
        val e = end.jObj("data")!!
        assertEquals("transport.http.end", e.jStr("type"))
        assertEquals(200L, e.jLong("status"))
        assertEquals(5L, e.jLong("bytes"))
        assertEquals("none", host.httpAuth)
        // path sanitized: access_token never forwarded
        val open2 = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject {
            put("type", "transport.http.open"); put("id", "h2"); put("method", "POST"); put("path", "/v1/echo?access_token=SECRET&x=1")
            put("auth", "session"); put("body_mode", "chunks"); put("timeout_ms", 5000)
        }) { open2.complete(it as JsonObject) }
        assertEquals(true, withTimeout(2000) { open2.await() }.jBool("ok"))
        val chunkReply = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject {
            put("type", "transport.http.chunk"); put("id", "h2"); put("seq", 0L)
            put("data_base64", NativeTransportBridge.encodeBase64("abc".toByteArray()))
        }) { chunkReply.complete(it as JsonObject) }
        assertEquals(true, withTimeout(2000) { chunkReply.await() }.jBool("ok"))
        val endReply = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject { put("type", "transport.http.end"); put("id", "h2") }) { endReply.complete(it as JsonObject) }
        assertEquals(true, withTimeout(2000) { endReply.await() }.jBool("ok"))
        awaitPush("transport.http.end")
        assertEquals("POST", host.httpMethod)
        assertEquals("/v1/echo?x=1", host.httpPath)
        assertEquals("session", host.httpAuth)
        assertEquals("abc", String(host.httpBody!!))

        // error push
        host.httpError = java.io.IOException("offline")
        val open3 = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject {
            put("type", "transport.http.open"); put("id", "h3"); put("method", "GET"); put("path", "/v1/x"); put("body_mode", "none")
        }) { open3.complete(it as JsonObject) }
        val er = awaitPush("transport.http.error")
        assertEquals("transport.http.error", er.jObj("data")!!.jStr("type"))
        assertEquals("network", er.jObj("data")!!.jStr("code"))
    }

    @Test fun wsAndBinaryDelegation() = runBlocking {
        val open = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject {
            put("type", "transport.ws.open"); put("id", "w1"); put("path", "/v1/browser/websockify?task=t1"); put("protocols", kotlinx.serialization.json.buildJsonArray { add(JsonPrimitive("binary")) })
        }) { open.complete(it as JsonObject) }
        assertEquals(true, withTimeout(2000) { open.await() }.jBool("ok"))
        host.wsOpenHandler!!.invoke("binary")
        val of = awaitPush("transport.ws.open").jObj("data")!!
        assertEquals("transport.ws.open", of.jStr("type"))
        assertEquals("binary", of.jStr("protocol"))
        host.wsMessageHandler!!.invoke("hi", null)
        val mf = awaitPush("transport.ws.message").jObj("data")!!
        assertEquals(true, mf.jBool("text"))
        assertEquals("hi", String(NativeTransportBridge.decodeBase64(mf.jStr("data_base64")!!)!!))
        val send = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject {
            put("type", "transport.ws.send"); put("id", "w1"); put("data_base64", NativeTransportBridge.encodeBase64("yo".toByteArray())); put("text", true)
        }) { send.complete(it as JsonObject) }
        assertEquals(true, withTimeout(2000) { send.await() }.jBool("ok"))
        assertEquals("yo", String(host.wsSent!!)); assertEquals(true, host.wsSentText)
        val close = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject { put("type", "transport.ws.close"); put("id", "w1"); put("code", 1000); put("reason", "bye") }) {
            close.complete(it as JsonObject)
        }
        assertEquals(true, withTimeout(2000) { close.await() }.jBool("ok"))
        assertEquals(1000, host.wsClosed!!.first)
        assertEquals("transport.ws.close", awaitPush("transport.ws.close").jObj("data")!!.jStr("type"))

        val bin = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject {
            put("type", "transport.binary"); put("data_base64", NativeTransportBridge.encodeBase64(byteArrayOf(1, 2, 3)))
        }) { bin.complete(it as JsonObject) }
        assertEquals(true, withTimeout(2000) { bin.await() }.jBool("ok"))
        assertTrue(host.binaryBytes!!.contentEquals(byteArrayOf(1, 2, 3)))
    }

    @Test fun authFlowReturnsNativeSessionWithoutRefreshToken() = runBlocking {
        val reply = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject {
            put("type", "transport.auth.login"); put("base", "http://127.0.0.1:18810"); put("display_name", "Phone")
        }) { reply.complete(it as JsonObject) }
        val r = withTimeout(2000) { reply.await() }
        assertEquals(true, r.jBool("ok"))
        val s = r.jObj("session")!!
        assertEquals("tok-login", s.jStr("access_token"))
        assertNull(s.jStr("refresh_token"))
        assertEquals(1, s.jLong("transport_protocol")?.toInt())
        val pushed = awaitPush("transport.session")
        assertEquals("tok-login", pushed.jObj("data")!!.jStr("access_token"))
    }

    @Test fun startReplaysCachedStateAndFullHello() = runBlocking {
        pushFrames()
        val rawHello = buildJsonObject {
            put("coreId", "core-1")
            put("seq", 7L)
            put("last_seq", 3L)
            put("client_config", buildJsonObject { put("values", buildJsonObject { put("x", 1) }) })
            put("host_id", "host-1")
            put("role", "local")
            put("disk", buildJsonObject { put("level", "low") })
            put("deps", buildJsonObject { put("ok", false) })
            put("voice", buildJsonObject { put("asr_models", kotlinx.serialization.json.buildJsonArray {}) })
            put("soul", buildJsonObject { put("typing_ping_ms", 1500) })
            put("modules", buildJsonObject { put("chat", buildJsonObject { put("enabled", true) }) })
            put("status", buildJsonObject {})
            put("roster", kotlinx.serialization.json.buildJsonArray {})
            put("proto", 1)
            put("epoch", "ep-1")
            put("reset", true)
            put("started_at", 12345L)
        }
        val hello = GraphTransportHost.helloPayload(
            raw = rawHello,
            coreId = "core-1",
            helloSeq = 7L,
            lastSeq = 3L,
            namingAsked = false,
            credentialMasking = true,
            restarting = "soon",
            nowMs = 999L,
            platform = "android",
        )
        val state = buildJsonObject {
            put("state", "connected"); put("coreId", "core-1"); put("via", "http://192.168.1.5:18810")
            put("via_relay", false); put("uses_relay_http", false); put("http_base", "http://192.168.1.5:18810"); put("seq", 9)
        }
        host.onState!!.invoke(state)
        host.onHello!!.invoke(hello)
        pushFrames()
        val startReply = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject {
            put("type", "transport.start")
            put("session", ShellContract.nativeSessionJson("http://core", "n1", "tok"))
            put("last_seq", 0L)
        }) { startReply.complete(it as JsonObject) }
        val sr = withTimeout(2000) { startReply.await() }
        assertEquals(true, sr.jBool("ok"))
        assertTrue(sr.jLong("generation")!! >= 0L)
        val frames = pushFrames()
        val statePush = frames.first { it.jStr("channel") == "transport.state" }.jObj("data")!!
        assertEquals("connected", statePush.jStr("state"))
        assertEquals("http://192.168.1.5:18810", statePush.jStr("via"))
        val helloPush = frames.first { it.jStr("channel") == "transport.hello" }.jObj("data")!!
        assertEquals("core-1", helloPush.jStr("coreId"))
        assertEquals("http://192.168.1.5:18810", statePush.jStr("via"))
        assertEquals("host-1", helloPush.jStr("host_id"))
        assertEquals("local", helloPush.jStr("role"))
        assertEquals("low", helloPush.jObj("disk")!!.jStr("level"))
        assertEquals(false, helloPush.jObj("deps")!!.jBool("ok"))
        assertEquals(1500L, helloPush.jObj("soul")!!.jLong("typing_ping_ms"))
        assertTrue(helloPush.jObj("client_config") != null)
        assertTrue(helloPush.jObj("modules") != null)
        assertTrue(helloPush.jArr("roster") != null)
        assertEquals(1L, helloPush.jLong("proto"))
        assertEquals("ep-1", helloPush.jStr("epoch"))
        assertEquals(true, helloPush.jBool("resync"))
        assertEquals("soon", helloPush.jStr("restarting"))
        assertEquals("android", helloPush.jStr("platform"))
        assertEquals(12345L, helloPush.jLong("started_at"))
    }

    @Test fun stopAndSessionClearResetEventRingAndLastHello() = runBlocking {
        val hello = buildJsonObject { put("coreId", "core-1"); put("seq", 1L); put("last_seq", 0L) }
        val ev = { i: Int -> buildJsonObject { put("event", "ev$i"); put("payload", buildJsonObject {}); put("seq", i.toLong()); put("ts_ms", i.toLong()) } }
        host.onHello!!.invoke(hello)
        host.onEvent!!.invoke(ev(1)); host.onEvent!!.invoke(ev(2))
        // stop 清空事件环与 lastHello
        bridge.stop("user")
        pushFrames()
        val start1 = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject {
            put("type", "transport.start"); put("session", ShellContract.nativeSessionJson("http://core", "n1", "tok")); put("last_seq", 0L)
        }) { start1.complete(it as JsonObject) }
        withTimeout(2000) { start1.await() }
        val afterStop = pushFrames()
        assertTrue("旧事件不能在 stop 后重放", afterStop.none { it.jStr("channel") == "transport.event" })
        assertTrue("lastHello 应在 stop 后清空", afterStop.none { it.jStr("channel") == "transport.hello" })

        // session.clear 也清空事件环
        host.onEvent!!.invoke(ev(3))
        val clearDone = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject { put("type", "session.clear"); put("scope", "local"); put("clear_boot_cache", true) }) {
            clearDone.complete(it as JsonObject)
        }
        withTimeout(3000) { clearDone.await() }
        pushFrames()
        val start2 = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject {
            put("type", "transport.start"); put("session", ShellContract.nativeSessionJson("http://core", "n1", "tok")); put("last_seq", 0L)
        }) { start2.complete(it as JsonObject) }
        withTimeout(2000) { start2.await() }
        assertTrue(pushFrames().none { it.jStr("channel") == "transport.event" })
    }

    @Test fun replayCurrentConnectionReplaysStateAndHelloAfterPreReadyQueueClear() = runBlocking {
        pushFrames()
        val state = buildJsonObject {
            put("state", "connected"); put("coreId", "core-1"); put("via", "http://192.168.1.5:18810")
            put("via_relay", false); put("uses_relay_http", false); put("http_base", "http://192.168.1.5:18810"); put("seq", 4)
        }
        val hello = buildJsonObject { put("coreId", "core-1"); put("seq", 7L); put("last_seq", 3L); put("host_id", "host-1") }
        host.onState!!.invoke(state)
        host.onHello!!.invoke(hello)
        // Simulate ShellWebHost.onPageStarted clearing pushes queued before the page became ready.
        pushFrames()
        bridge.replayCurrentConnection()
        val frames = pushFrames()
        val statePush = frames.first { it.jStr("channel") == "transport.state" }.jObj("data")!!
        assertEquals("connected", statePush.jStr("state"))
        assertEquals("http://192.168.1.5:18810", statePush.jStr("via"))
        val helloPush = frames.first { it.jStr("channel") == "transport.hello" }.jObj("data")!!
        assertEquals("core-1", helloPush.jStr("coreId"))
        assertEquals("host-1", helloPush.jStr("host_id"))
        assertEquals(7L, helloPush.jLong("seq"))
    }

    @Test fun replayCurrentConnectionRebuildsConnectionAfterSessionSwitchClearsCache() = runBlocking {
        pushFrames()
        val oldSession = ShellContract.nativeSessionJson("http://old.test", "n1", "tok", hostId = "h1")
        val newSession = ShellContract.nativeSessionJson("http://new.test", "n1", "tok", hostId = "h1")
        host.session = oldSession
        host.applySavedSession = true
        host.status = buildJsonObject {
            put("state", "connected"); put("coreId", "core-2"); put("via", "http://new.test")
            put("via_relay", false); put("uses_relay_http", false); put("http_base", "http://new.test"); put("seq", 8)
        }
        host.currentHelloPayload = buildJsonObject {
            put("coreId", "core-2"); put("seq", 11L); put("last_seq", 5L); put("host_id", "h1")
        }
        host.onState!!.invoke(host.status)
        host.onHello!!.invoke(host.currentHelloPayload!!)
        pushFrames()
        val saveReply = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject { put("type", "session.save"); put("session", newSession) }) {
            saveReply.complete(it as JsonObject)
        }
        assertEquals(true, withTimeout(2000) { saveReply.await() }.jBool("ok"))
        // Cross-core save cleared lastHello/lastState; a reloaded page must still get the active connection.
        pushFrames()
        bridge.replayCurrentConnection()
        val frames = pushFrames()
        val statePush = frames.first { it.jStr("channel") == "transport.state" }.jObj("data")!!
        assertEquals("connected", statePush.jStr("state"))
        assertEquals("core-2", statePush.jStr("coreId"))
        val helloPush = frames.first { it.jStr("channel") == "transport.hello" }.jObj("data")!!
        assertEquals("core-2", helloPush.jStr("coreId"))
        assertEquals("h1", helloPush.jStr("host_id"))
        assertEquals(11L, helloPush.jLong("seq"))
    }

    @Test fun sessionChangedCallbackFiresForSaveClearAndHostPush() = runBlocking {
        var changes = 0
        bridge.onSessionChanged = { changes++ }
        val saved = ShellContract.nativeSessionJson("http://core", "n1", "tok", hostId = "h1")
        val saveReply = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject { put("type", "session.save"); put("session", saved) }) { saveReply.complete(it as JsonObject) }
        withTimeout(2000) { saveReply.await() }
        assertEquals(1, changes)
        host.onSession!!.invoke(saved)
        assertEquals(2, changes)
        val clearReply = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject { put("type", "session.clear"); put("scope", "local") }) { clearReply.complete(it as JsonObject) }
        withTimeout(3000) { clearReply.await() }
        assertEquals(3, changes)
    }

    @Test fun pendingCandidateAuthIsNotPushedUntilSessionSave() = runBlocking {
        host.authPending = true
        pushFrames()
        val reply = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject {
            put("type", "transport.auth.login"); put("base", "http://other"); put("display_name", "Phone")
        }) { reply.complete(it as JsonObject) }
        val r = withTimeout(2000) { reply.await() }
        assertEquals(true, r.jBool("ok"))
        val session = r.jObj("session")!!
        assertEquals("tok-login", session.jStr("access_token"))
        assertNull("内部 pending 标记不能泄露给页面", session.jStr("__pending_auth"))
        assertTrue(pushFrames().none { it.jStr("channel") == "transport.session" })
    }

    @Test fun targetedAuthCancelCancelsMatchingJob() = runBlocking {
        host.authBlock = CompletableDeferred()
        host.authStarted = CompletableDeferred()
        val reply = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject {
            put("type", "transport.auth.login"); put("id", "cand-1"); put("base", "http://other")
        }) { reply.complete(it as JsonObject) }
        withTimeout(2000) { host.authStarted!!.await() }
        val cancelReply = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject { put("type", "transport.auth.cancel"); put("id", "cand-1") }) {
            cancelReply.complete(it as JsonObject)
        }
        withTimeout(2000) { cancelReply.await() }
        val r = withTimeout(2000) { reply.await() }
        assertEquals(false, r.jBool("ok"))
        assertEquals("cancelled", r.jObj("error")!!.jStr("code"))
    }

    @Test fun wsFailurePushesWsError() = runBlocking {
        pushFrames()
        val open = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject {
            put("type", "transport.ws.open"); put("id", "w2"); put("path", "/v1/browser/websockify")
        }) { open.complete(it as JsonObject) }
        assertEquals(true, withTimeout(2000) { open.await() }.jBool("ok"))
        host.wsErrorHandler!!.invoke("network", "boom")
        val frame = awaitPush("transport.ws.error").jObj("data")!!
        assertEquals("transport.ws.error", frame.jStr("type"))
        assertEquals("w2", frame.jStr("id"))
        assertEquals("network", frame.jStr("code"))
        assertEquals("boom", frame.jStr("message"))
    }

    @Test fun coreMediaProxyOnlyAllowsCoreHosts() = runBlocking {
        host.httpResult = HttpResult(200, mapOf("Content-Type" to "image/png"), byteArrayOf(1, 2, 3))
        host.coreAllowed = false
        assertFalse(bridge.isProxyableCoreUrl("https://evil.test/x.png"))
        assertNull(bridge.proxyCoreRequest("GET", "https://evil.test/x.png", emptyMap()))
        host.coreAllowed = true
        assertTrue(bridge.isProxyableCoreUrl("https://core.test/v1/artifacts/a/file"))
        val res = bridge.proxyCoreRequest("GET", "https://core.test/v1/artifacts/a/file", mapOf("Range" to "bytes=0-1"))
        assertTrue(res != null)
        assertEquals(200, res!!.status)
        assertEquals("session", host.httpAuth)
        assertEquals("GET", host.httpMethod)
        assertEquals(mapOf("Range" to "bytes=0-1"), host.httpHeaders)
        assertNull(bridge.proxyCoreRequest("POST", "https://core.test/v1/artifacts/a/file", emptyMap()))
    }

    @Test fun graphHostAuthBindingAndHelloHelpers() {
        assertTrue(GraphTransportHost.authCommitsImmediately("", "hostB"))
        assertTrue(GraphTransportHost.authCommitsImmediately("hostA", ""))
        assertTrue(GraphTransportHost.authCommitsImmediately("HOSTA", "hosta"))
        assertFalse(GraphTransportHost.authCommitsImmediately("hostA", "hostB"))
        val pending = buildJsonObject {
            put("host_id", "hostB"); put("base", "http://new.test"); put("refresh_token", "rt")
        }
        assertTrue(GraphTransportHost.pendingMatches(pending, "http://new.test/", "hostB"))
        assertFalse(GraphTransportHost.pendingMatches(pending, "http://new.test", "hostA"))
        assertFalse(GraphTransportHost.pendingMatches(pending, "http://old.test", "hostB"))
        assertEquals("http://connected", actualTransportBase("http://connected", "http://session"))
        assertEquals("http://session", actualTransportBase(null, "http://session"))
    }

    @Test fun helloPayloadStripsEnvelopeAndNativeCredentialsButKeepsPublicFields() {
        val raw = buildJsonObject {
            put("type", "hello_ok")
            put("core_id", "core-abc")
            put("seq", 12L)
            put("min_proto", 2)
            put("reset", true)
            put("reset_reason", "gap")
            put("client_config", buildJsonObject { put("rev", 7) })
            put("restarting", buildJsonObject { put("reason", "deploy"); put("eta_s", 45) })
            put("future_feature", buildJsonObject { put("deep", buildJsonObject { put("flag", true) }) })
            put("auth", buildJsonObject { put("access_token", "new-access"); put("refresh_token", "new-refresh") })
            put("refresh_token", "rt-secret")
            put("device_secret", "pds-secret")
            put("access_token", "at-secret")
        }
        val h = GraphTransportHost.helloPayload(
            raw = raw,
            coreId = "",
            helloSeq = 12L,
            lastSeq = 3L,
            namingAsked = null,
            credentialMasking = null,
            restarting = "soon",
            nowMs = 999L,
            platform = "android",
        )
        assertEquals("core-abc", h.jStr("coreId"))
        assertEquals("core-abc", h.jStr("core_id"))
        assertEquals(12L, h.jLong("seq"))
        assertEquals(3L, h.jLong("last_seq"))
        assertEquals(2L, h.jLong("min_proto"))
        assertEquals(true, h.jBool("reset"))
        assertEquals("gap", h.jStr("reset_reason"))
        assertEquals(true, h.jBool("resync"))
        assertEquals(7L, h.jObj("client_config")!!.jLong("rev"))
        assertEquals("deploy", h.jObj("restarting")!!.jStr("reason"))
        assertEquals(45L, h.jObj("restarting")!!.jLong("eta_s"))
        assertEquals(true, h.jObj("future_feature")!!.jObj("deep")!!.jBool("flag"))
        assertEquals("android", h.jStr("platform"))
        for (private in listOf("type", "auth", "refresh_token", "device_secret", "access_token")) {
            assertNull("hello 不把 $private 交给页面", h[private])
        }
    }

    @Test fun lastHelloOnlyValidAndDerivedWhileConnected() = runBlocking {
        pushFrames()
        host.status = buildJsonObject { put("state", "reconnecting"); put("seq", 2) }
        host.onState!!.invoke(host.status)
        val stale = buildJsonObject { put("coreId", "old"); put("seq", 1L) }
        host.onHello!!.invoke(stale)
        host.currentHelloPayload = buildJsonObject { put("coreId", "stale-derive"); put("seq", 9L) }
        pushFrames()
        bridge.replayCurrentConnection()
        var frames = pushFrames()
        assertTrue("非 connected 不得推 hello", frames.none { it.jStr("channel") == "transport.hello" })

        val startReply = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject {
            put("type", "transport.start")
            put("session", ShellContract.nativeSessionJson("http://core", "n1", "tok"))
            put("last_seq", 0L)
        }) { startReply.complete(it as JsonObject) }
        assertEquals(true, withTimeout(2000) { startReply.await() }.jBool("ok"))
        assertTrue("非 connected 的 transport.start 不得重放旧 hello", pushFrames().none { it.jStr("channel") == "transport.hello" })

        // 回到 connected：允许从当前连接派生 hello
        host.status = buildJsonObject { put("state", "connected"); put("coreId", "core-1"); put("seq", 3) }
        host.onState!!.invoke(host.status)
        pushFrames()
        bridge.replayCurrentConnection()
        frames = pushFrames()
        val hello = frames.first { it.jStr("channel") == "transport.hello" }.jObj("data")!!
        assertEquals("stale-derive", hello.jStr("coreId"))

        // 再次离开 connected：旧 hello 立即失效，哪怕 host 还能给出 currentHello 也不得再派生
        host.status = buildJsonObject { put("state", "connecting"); put("seq", 4) }
        host.onState!!.invoke(host.status)
        pushFrames()
        bridge.replayCurrentConnection()
        assertTrue("离开 connected 后不得再推 / 派生 hello", pushFrames().none { it.jStr("channel") == "transport.hello" })
    }

}

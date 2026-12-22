// Core 回的三个「可以稍后重试」的错误码（timeout / too_large / overloaded，proto/CONTRACT.md 通用错误，M58）：
// 读类请求自动重试一次，写类不重试；本地等超时（remote = false）不重试；三个码的用户文案复用现有的 err_timeout，不新增字符串资源。
// 假 Core 对 MockWebServer 跑真实 WS 帧。
package dev.yoli.pam

import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.CoreClient
import dev.yoli.pam.net.Credentials
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.Backoff
import dev.yoli.pam.proto.FrameCodec
import dev.yoli.pam.proto.str
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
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
import java.util.concurrent.atomic.AtomicInteger

class RetryLaterCodesTest {
    private lateinit var server: MockWebServer
    private lateinit var scope: CoroutineScope
    private val http = OkHttpClient()
    private val seq = object : CoreClient.SeqStore { override var lastSeq: Long = 0 }

    /** 假 Core：`code` 非空时，前 `failTimes` 次收到 `method` 就回这个错误码，之后回成功；记下每个方法收到几次。 */
    private class FakeCore(val code: String, val failTimes: Int, val counts: MutableMap<String, AtomicInteger>) : WebSocketListener() {
        lateinit var ws: WebSocket
        override fun onOpen(webSocket: WebSocket, response: Response) { ws = webSocket }
        override fun onMessage(webSocket: WebSocket, text: String) {
            val f = FrameCodec.json.parseToJsonElement(text) as JsonObject
            when (f.str("type")) {
                "hello" -> ws.send("""{"type":"hello_ok","core_id":"heyi","seq":5}""")
                "ping" -> ws.send("""{"type":"pong"}""")
                "req" -> {
                    val m = f.str("method") ?: ""
                    val id = f.str("id")
                    if (m == "background.status") { ws.send("""{"type":"res","id":"$id","ok":true,"result":{}}"""); return }
                    val n = counts.getOrPut(m) { AtomicInteger() }.incrementAndGet()
                    if (n <= failTimes) ws.send("""{"type":"res","id":"$id","ok":false,"error":{"code":"$code","message":"x"}}""")
                    else ws.send("""{"type":"res","id":"$id","ok":true,"result":{"n":$n}}""")
                }
            }
        }
    }

    @Before fun setUp() { server = MockWebServer(); server.start(); scope = CoroutineScope(SupervisorJob() + Dispatchers.IO) }
    @After fun tearDown() { scope.cancel(); runCatching { server.close() } }

    private fun client() = CoreClient(
        http, scope,
        credentials = { Credentials(server.url("/v1/ws").toString().replace("http", "ws"), "tok", "node-1") },
        refreshAuth = { false }, seqStore = seq, backoff = Backoff(initialMs = 50, maxMs = 200),
    )

    private suspend fun connected(core: FakeCore): CoreClient {
        server.enqueue(MockResponse().withWebSocketUpgrade(core))
        val c = client(); c.start()
        withTimeout(5_000) { c.state.first { it is ConnState.Connected } }
        return c
    }

    @Test fun codesAndReadMethods() {
        assertEquals(setOf("timeout", "too_large", "overloaded"), CoreClient.RETRY_LATER_CODES)
        for (m in listOf("goals.list", "goals.get", "chat.history", "core.status")) assertTrue(m, CoreClient.isReadMethod(m))
        for (m in listOf("chat.stream", "data.export", "goals.update", "node.register", "chat.mark_seen", "approval.decide")) assertFalse(m, CoreClient.isReadMethod(m))
    }

    @Test fun readRequestRetriesOnceForEachCode() = runBlocking {
        for (code in listOf("timeout", "too_large", "overloaded")) {
            val counts = mutableMapOf<String, AtomicInteger>()
            val c = connected(FakeCore(code, 1, counts))
            val r = c.request("goals.list")
            assertEquals("$code：第二次成功", 2, r["n"].toString().toInt())
            assertEquals(2, counts["goals.list"]!!.get())
            c.stop()
        }
    }

    @Test fun readRequestRetriesOnlyOnce() = runBlocking {
        val counts = mutableMapOf<String, AtomicInteger>()
        val c = connected(FakeCore("overloaded", 5, counts))
        val err = runCatching { c.request("goals.list") }.exceptionOrNull()
        assertTrue(err is RpcException); assertEquals("overloaded", (err as RpcException).code); assertTrue(err.remote)
        assertEquals(2, counts["goals.list"]!!.get())  // 一次原请求 + 一次重试
        c.stop()
    }

    @Test fun writeRequestIsNeverRetried() = runBlocking {
        val counts = mutableMapOf<String, AtomicInteger>()
        val c = connected(FakeCore("timeout", 1, counts))
        val err = runCatching { c.request("goals.update") }.exceptionOrNull()
        assertTrue(err is RpcException); assertEquals("timeout", (err as RpcException).code)
        assertEquals(1, counts["goals.update"]!!.get())
        c.stop()
    }
}

// 刚连上的首批请求（node.register / feed.list / chat.history …）没有任何回音时，不等 30 s 超时：先 ping 探一下，探不通就判死路、断开换路。
// 假连接对 MockWebServer 跑真实 WS 帧。时限（firstReplyMs / firstProbeMs）调小到几百毫秒，语义和线上常量（CoreClient.FIRST_REPLY_MS / FIRST_PROBE_MS）一致。
package dev.yoli.pam

import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.CoreClient
import dev.yoli.pam.net.Credentials
import dev.yoli.pam.net.RouteStats
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.Backoff
import dev.yoli.pam.proto.FrameCodec
import dev.yoli.pam.proto.jsonOf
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
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.util.concurrent.CopyOnWriteArrayList

class FirstRequestReroutingTest {
    private lateinit var server: MockWebServer
    private lateinit var scope: CoroutineScope
    private val http = OkHttpClient()
    private val seq = object : CoreClient.SeqStore { override var lastSeq: Long = 0 }

    /** 假 Core 的一条连接。answerPing：回 pong；replyAfterMs：收到 req 后过多久回 res（null = 永远不回，模拟死路）。 */
    private class Conn(val answerPing: Boolean = true, val replyAfterMs: Long? = 0) : WebSocketListener() {
        val methods = CopyOnWriteArrayList<String>()
        @Volatile var pings = 0
        lateinit var ws: WebSocket
        override fun onOpen(webSocket: WebSocket, response: Response) { ws = webSocket }
        override fun onMessage(webSocket: WebSocket, text: String) {
            val f = FrameCodec.json.parseToJsonElement(text) as JsonObject
            when (f.str("type")) {
                "hello" -> webSocket.send("""{"type":"hello_ok","core_id":"heyi","seq":5}""")
                "ping" -> { pings++; if (answerPing) webSocket.send("""{"type":"pong"}""") }
                "req" -> {
                    methods += f.str("method") ?: ""
                    val id = f.str("id")
                    replyAfterMs?.let { ms ->
                        Thread { if (ms > 0) Thread.sleep(ms); runCatching { webSocket.send("""{"type":"res","id":"$id","ok":true,"result":{"from":"core"}}""") } }.start()
                    }
                }
            }
        }
    }

    private fun queue(vararg c: Conn) = c.forEach { server.enqueue(MockResponse().withWebSocketUpgrade(it)) }

    /** 每次取凭据记下用的入口：入口按次序 path-a、path-b…（地址都指向同一个假服务器） */
    private fun client(creds: MutableList<String>, firstReplyMs: Long = 300, firstProbeMs: Long = 300, cooldownMs: Long = 0) = CoreClient(
        http, scope,
        credentials = {
            val base = "https://path-${'a' + creds.size}"
            creds += base
            Credentials(server.url("/v1/ws").toString().replace("http", "ws"), "tok", "node-1", base = base)
        },
        refreshAuth = { false }, seqStore = seq,
        pingIntervalMs = 60_000, pongTimeoutMs = 30_000, // 心跳放得很长：只测首批请求这一条判定
        backoff = Backoff(initialMs = 50, maxMs = 200),
        stats = RouteStats(),
        firstReplyMs = firstReplyMs, firstProbeMs = firstProbeMs, deadPathCooldownMs = cooldownMs,
    )

    @Before fun setUp() {
        server = MockWebServer(); server.start()
        scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    }

    @After fun tearDown() {
        scope.cancel(); runCatching { server.close() }
    }

    /** 首批请求没回音、ping 也没回音：不等 30 s，换到下一条路；读请求在新连接上补发一次拿到结果 */
    @Test fun deadPathRerouteResendsSafeRead() = runBlocking {
        val dead = Conn(answerPing = false, replyAfterMs = null)
        val good = Conn()
        queue(dead, good)
        val creds = mutableListOf<String>()
        val c = client(creds)
        c.start()
        withTimeout(5_000) { c.state.first { it is ConnState.Connected } }
        val t0 = System.nanoTime()
        val r = withTimeout(10_000) { c.request("feed.list", timeoutMs = 30_000) }
        val took = (System.nanoTime() - t0) / 1_000_000
        assertEquals("core", r.str("from"))
        assertTrue("应远小于 30 s 超时，实际 $took ms", took < 5_000)
        assertEquals(listOf("https://path-a", "https://path-b"), creds) // 换了一条路重新取凭据
        assertTrue("feed.list" in dead.methods && dead.pings >= 1)       // 死路上发过请求、也探过
        assertEquals(1, good.methods.count { it == "feed.list" })        // 新路上补发一次
        c.stop()
    }

    /** 写请求换路后不自动重发：第一次可能已经到了 Core，由调用方决定；新连接上收不到它 */
    @Test fun writeRequestIsNotResentAfterReroute() = runBlocking {
        val dead = Conn(answerPing = false, replyAfterMs = null)
        val good = Conn()
        queue(dead, good)
        val creds = mutableListOf<String>()
        val c = client(creds)
        c.start()
        withTimeout(5_000) { c.state.first { it is ConnState.Connected } }
        val err = withTimeout(10_000) { runCatching { c.request("devices.remove", jsonOf("node_id" to "x"), timeoutMs = 30_000) }.exceptionOrNull() }
        assertTrue(err is RpcException); assertEquals("disconnected", (err as RpcException).code)
        withTimeout(5_000) { c.state.first { it is ConnState.Connected } }
        delay(300)
        assertEquals(1, dead.methods.count { it == "devices.remove" })
        assertFalse("写请求不该在新连接上重发", "devices.remove" in good.methods)
        assertEquals(2, creds.size)
        c.stop()
    }

    /** 合法的慢：ping 没回音但真正的回包在探测窗口内到了 → 不换路 */
    @Test fun slowButRepliesWithinProbeDoesNotReroute() = runBlocking {
        val slow = Conn(answerPing = false, replyAfterMs = 450) // 首个 300 ms 静默后发 ping，450 ms 回包，落在 300+300 窗口内
        queue(slow)
        val creds = mutableListOf<String>()
        val c = client(creds)
        c.start()
        withTimeout(5_000) { c.state.first { it is ConnState.Connected } }
        val r = withTimeout(10_000) { c.request("feed.list") }
        assertEquals("core", r.str("from"))
        delay(300)
        assertEquals(1, creds.size)
        c.stop()
    }

    /** 合法的慢：回包很晚（超过探测窗口），但 ping 有回音 = 链路活着，不换路，照原超时等到回包 */
    @Test fun slowButLinkAliveDoesNotReroute() = runBlocking {
        val slow = Conn(answerPing = true, replyAfterMs = 1_500)
        queue(slow)
        val creds = mutableListOf<String>()
        val c = client(creds, firstReplyMs = 300, firstProbeMs = 300)
        c.start()
        withTimeout(5_000) { c.state.first { it is ConnState.Connected } }
        val r = withTimeout(10_000) { c.request("feed.list") }
        assertEquals("core", r.str("from"))
        assertEquals(1, creds.size)
        assertTrue(slow.pings >= 1) // 确实探过，只是探通了
        c.stop()
    }

    /** 这条连接已经回过包（线路验证过）：之后的请求只走原来的超时，不触发首批判定 */
    @Test fun provenConnectionKeepsNormalTimeout() = runBlocking {
        val core = object : WebSocketListener() {
            var first = true
            lateinit var ws: WebSocket
            override fun onOpen(webSocket: WebSocket, response: Response) { ws = webSocket }
            override fun onMessage(webSocket: WebSocket, text: String) {
                val f = FrameCodec.json.parseToJsonElement(text) as JsonObject
                when (f.str("type")) {
                    "hello" -> webSocket.send("""{"type":"hello_ok","core_id":"heyi","seq":5}""")
                    "ping" -> webSocket.send("""{"type":"pong"}""")
                    "req" -> if (first) { first = false; webSocket.send("""{"type":"res","id":"${f.str("id")}","ok":true,"result":{}}""") } // 只回第一个
                }
            }
        }
        server.enqueue(MockResponse().withWebSocketUpgrade(core))
        val creds = mutableListOf<String>()
        val c = client(creds, firstReplyMs = 200, firstProbeMs = 100)
        c.start()
        withTimeout(5_000) { c.state.first { it is ConnState.Connected } }
        delay(500) // 等 hello_ok 后自发的 background.status 拿到那条唯一的回包
        val err = withTimeout(10_000) { runCatching { c.request("feed.list", timeoutMs = 1_500) }.exceptionOrNull() }
        assertTrue(err is RpcException); assertEquals("timeout", (err as RpcException).code)
        assertEquals(1, creds.size) // 没换路
        c.stop()
    }

    /** 统一状态机：死路重选达到上限后，黑洞连接仍必须在探测预算内关闭恢复（不能退回等满 30 s 业务超时） */
    @Test fun silentConnectionsCloseBoundedEvenAfterRerouteCap() = runBlocking {
        queue(Conn(false, null), Conn(false, null), Conn(false, null), Conn(false, null))
        val creds = mutableListOf<String>()
        val c = client(creds, cooldownMs = 0)
        c.start()
        withTimeout(5_000) { c.state.first { it is ConnState.Connected } }
        val t0 = System.nanoTime()
        val first = withTimeout(10_000) { runCatching { c.request("feed.list", timeoutMs = 30_000) }.exceptionOrNull() }
        val took = (System.nanoTime() - t0) / 1_000_000
        assertTrue(first is RpcException); assertEquals("disconnected", (first as RpcException).code)
        assertTrue("应在探测预算 + 安全补发一次后有界返回（实际 $took ms）", took < 5_000)
        assertTrue("换路达到上限后连接仍关闭并在新连接恢复（实际 ${creds.size} 条）", creds.size >= 3)
        c.stop()
    }

    /** 冷却只限制死路重选次数，不得让一个已确认完全失效的连接永久保留 */
    @Test fun blackholeStillClosesWhenDeadPathCooldownBlocksReroute() = runBlocking {
        queue(Conn(false, null), Conn(false, null), Conn(false, null))
        val creds = mutableListOf<String>()
        val c = client(creds, cooldownMs = 60_000)
        c.start()
        withTimeout(5_000) { c.state.first { it is ConnState.Connected } }
        val err = withTimeout(10_000) { runCatching { c.request("feed.list", timeoutMs = 5_000) }.exceptionOrNull() }
        assertTrue(err is RpcException); assertEquals("disconnected", (err as RpcException).code)
        assertTrue("黑洞由唯一探测定论关闭并恢复，不按 5 s 业务超时僵住", creds.size >= 2)
        c.stop()
    }

    @Test fun resendSafeClassification() {
        for (m in listOf("feed.list", "sessions.list", "chat.history", "node.register", "chat.mark_seen", "core.status")) assertTrue(m, CoreClient.resendSafe(m))
        for (m in listOf("chat.stream", "chat.option.select", "devices.remove", "session.delete", "phone.task", "client.invoke.result")) assertFalse(m, CoreClient.resendSafe(m))
    }
}

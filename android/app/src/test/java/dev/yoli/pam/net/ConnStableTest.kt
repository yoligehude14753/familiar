// 连接稳定性（2026-11-11 手机老断线）：进程被系统冻结后醒来不把冻结的那段当成「没回音」；回音慢不等于断；
// 连上之后断的第一次重连直接连回原线路；「等了多久」在回前台 / 点重试时重新起算；界面门槛。
// CoreClient 对 MockWebServer 跑真实 WS 帧，时钟注入（冻结 = 把单调时钟往前拨）。
package dev.yoli.pam.net

import dev.yoli.pam.proto.Backoff
import dev.yoli.pam.proto.FrameCodec
import dev.yoli.pam.proto.str
import dev.yoli.pam.ui.CONN_LAUNCH_FAILS
import dev.yoli.pam.ui.CONN_LAUNCH_MS
import dev.yoli.pam.ui.CONN_QUIET_MS
import dev.yoli.pam.ui.CONN_UNREACHABLE_FAILS
import dev.yoli.pam.ui.CONN_UNREACHABLE_MS
import dev.yoli.pam.ui.connUnreachable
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
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicLong

class ConnStableTest {
    private lateinit var server: MockWebServer
    private lateinit var scope: CoroutineScope
    private val seq = object : CoreClient.SeqStore { override var lastSeq: Long = 0 }
    /** 冻结 = 往这里加毫秒：单调时钟一下子跳过去，协程的 delay 不受影响（等同被挂起的进程醒来时那一拍来晚了） */
    private val skew = AtomicLong(0)
    private val wall = AtomicLong(1_000)

    /** 假 Core：回 hello_ok；ping 按 pongDelayMs 回 pong（null = 不回） */
    private inner class FakeCore(val id: String, val pongDelayMs: Long? = 0) : WebSocketListener() {
        val pings = AtomicInteger()
        @Volatile var ws: WebSocket? = null
        override fun onOpen(webSocket: WebSocket, response: Response) { ws = webSocket }
        override fun onMessage(webSocket: WebSocket, text: String) {
            val f = FrameCodec.json.parseToJsonElement(text) as JsonObject
            when (f.str("type")) {
                "hello" -> webSocket.send("""{"type":"hello_ok","core_id":"$id","seq":0}""")
                "ping" -> {
                    pings.incrementAndGet()
                    val d = pongDelayMs ?: return
                    Thread { Thread.sleep(d); webSocket.send("""{"type":"pong"}""") }.start()
                }
                "req" -> if (f.str("method") == "chat.stream") {
                    webSocket.send("""{"type":"res","id":"${f.str("id")}","ok":true,"result":{"message_id":"m1","session_id":"s1"}}""")
                }
            }
        }
    }

    private fun up(core: FakeCore) = server.enqueue(MockResponse().withWebSocketUpgrade(core))

    private fun client(ping: Long = 30_000, pongTimeout: Long = 1_000, creds: (suspend (CoreClient) -> Credentials)? = null): CoreClient {
        lateinit var c: CoreClient
        c = CoreClient(
            OkHttpClient(), scope,
            credentials = { creds?.invoke(c) ?: Credentials(server.url("/v1/ws").toString().replace("http", "ws"), "tok", "node-1", base = base()) },
            refreshAuth = { false }, seqStore = seq,
            pingIntervalMs = ping, pongTimeoutMs = pongTimeout, backoff = Backoff(initialMs = 50, maxMs = 200),
            clock = { System.nanoTime() / 1_000_000 + skew.get() }, wall = { wall.get() },
        )
        return c
    }

    private fun base() = server.url("/").toString().trimEnd('/')

    @Before fun setUp() {
        server = MockWebServer(); server.start()
        scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    }

    @After fun tearDown() { scope.cancel(); runCatching { server.close() } }

    // ---------- 冻结 / 睡眠 ----------
    @Test fun frozenWhileWaitingForPongIsNotJudgedDead() = runBlocking {
        // 探测发出后进程被冻住 1 分钟，醒来时 pong 还没读到（回音 500 ms 后才到）：旧逻辑按「已经等了 1 分钟」当场掐断
        val core = FakeCore("x", pongDelayMs = 500)
        up(core); up(FakeCore("y"))
        val c = client()
        c.start()
        withTimeout(5_000) { c.state.first { it == ConnState.Connected("x") } }
        c.probeNow()
        withTimeout(5_000) { while (core.pings.get() == 0) delay(20) }
        skew.addAndGet(60_000)
        delay(2_000)
        assertEquals(ConnState.Connected("x"), c.state.value)
        assertEquals(1, server.requestCount) // 没重连
        c.stop()
    }

    @Test fun wakingUpProbesAtOnce() = runBlocking {
        // 空闲心跳 30 s 一次；被冻过（哪怕只有几秒）醒来马上探一次，不等下一个 30 s
        val core = FakeCore("x")
        up(core)
        val c = client()
        c.start()
        withTimeout(5_000) { c.state.first { it == ConnState.Connected("x") } }
        delay(600)
        assertEquals(0, core.pings.get())
        skew.addAndGet(3_000)
        withTimeout(3_000) { while (core.pings.get() == 0) delay(20) }
        delay(1_500)
        assertEquals(ConnState.Connected("x"), c.state.value)
        c.stop()
    }

    @Test fun deadConnectionAfterWakeStillReconnects() = runBlocking {
        // 对照：醒来后连接真的没了（不回 pong）——探一次、等满一个窗口后照常判死重连
        val dead = FakeCore("x", pongDelayMs = null)
        up(dead); up(FakeCore("y"))
        val c = client()
        c.start()
        withTimeout(5_000) { c.state.first { it == ConnState.Connected("x") } }
        delay(600)
        skew.addAndGet(120_000)
        withTimeout(6_000) { c.state.first { it == ConnState.Connected("y") } }
        assertTrue(dead.pings.get() >= 1)
        c.stop()
    }

    @Test fun slowPongOnIdleHeartbeatIsNotADrop() = runBlocking {
        // 空闲心跳的回音晚到（1.5 s，超过急探的 1 s 门槛、在空闲的 2 s 门槛内）：不断
        val core = FakeCore("x", pongDelayMs = 1_500)
        up(core); up(FakeCore("y"))
        val c = client(ping = 300, pongTimeout = 1_000)
        c.start()
        withTimeout(5_000) { c.state.first { it == ConnState.Connected("x") } }
        withTimeout(8_000) { while (core.pings.get() < 2) delay(50) }
        assertEquals(ConnState.Connected("x"), c.state.value)
        assertEquals(1, server.requestCount)
        c.stop()
    }

    @Test fun suspendedAndRtt() {
        assertFalse(Liveness.suspended(gapMs = 250, tickMs = 250))
        assertFalse(Liveness.suspended(gapMs = 1_200, tickMs = 250)) // 调度抖动
        assertTrue(Liveness.suspended(gapMs = 1_750, tickMs = 250))
        assertTrue(Liveness.suspended(gapMs = 97_000, tickMs = 250))
        val rtt = Liveness.Rtt()
        assertEquals(5_000L, rtt.waitMs(5_000, 15_000)) // 没样本：按门槛
        rtt.add(400)
        assertEquals(5_000L, rtt.waitMs(5_000, 15_000)) // 快链路：门槛说了算
        repeat(20) { rtt.add(2_000) }
        assertTrue(rtt.waitMs(5_000, 15_000) in 7_000L..8_000L) // 慢链路：约 4 倍回音时延
        repeat(40) { rtt.add(9_000) }
        assertEquals(15_000L, rtt.waitMs(5_000, 15_000)) // 封顶
        assertEquals(20_000L, rtt.waitMs(20_000, 15_000)) // 门槛比封顶大时不被压低
    }

    // ---------- 断线后直接连回原线路 ----------
    @Test fun firstReconnectAfterDropGoesStraightBack() = runBlocking {
        val a = FakeCore("a")
        up(a); up(FakeCore("b"))
        val resumes = CopyOnWriteArrayList<String?>()
        val c = client(creds = { cl ->
            resumes += cl.takeResume() ?: "-"
            Credentials(server.url("/v1/ws").toString().replace("http", "ws"), "tok", "node-1", base = base())
        })
        c.start()
        withTimeout(5_000) { c.state.first { it == ConnState.Connected("a") } }
        a.ws!!.close(1012, null) // 连接断了（对端 / 链路）
        withTimeout(5_000) { c.state.first { it == ConnState.Connected("b") } }
        assertEquals(listOf("-", base()), resumes.toList()) // 第一次是正常选路；断线后那次带着原线路
        c.stop()
    }

    @Test fun failedStraightBackFallsToNormalRoutingWithoutPenalty() = runBlocking {
        val a = FakeCore("a")
        up(a)
        server.enqueue(MockResponse().setResponseCode(503)) // 直连原线路：握手不通
        up(FakeCore("b"))
        val resumes = CopyOnWriteArrayList<String?>()
        val failed = CopyOnWriteArrayList<String?>()
        val c = client(creds = { cl ->
            resumes += cl.takeResume() ?: "-"
            failed += cl.lastFailedUrl ?: "-"
            Credentials(server.url("/v1/ws").toString().replace("http", "ws"), "tok", "node-1", base = base())
        })
        c.start()
        withTimeout(5_000) { c.state.first { it == ConnState.Connected("a") } }
        a.ws!!.close(1012, null)
        withTimeout(5_000) { c.state.first { it == ConnState.Connected("b") } }
        assertEquals(listOf("-", base(), "-"), resumes.toList()) // 直连没成：下一轮按平常的选路
        assertEquals(listOf("-", "-", "-"), failed.toList())     // 没探过通不通，不记成坏线路
        c.stop()
    }

    @Test fun networkSwitchDoesNotGoStraightBack() = runBlocking {
        up(FakeCore("a")); up(FakeCore("b"))
        val resumes = CopyOnWriteArrayList<String?>()
        val c = client(creds = { cl ->
            resumes += cl.takeResume() ?: "-"
            Credentials(server.url("/v1/ws").toString().replace("http", "ws"), "tok", "node-1", base = base())
        })
        c.start()
        withTimeout(5_000) { c.state.first { it == ConnState.Connected("a") } }
        c.forceReconnect() // 默认网络换了：新网络要重新选路
        withTimeout(5_000) { c.state.first { it == ConnState.Connected("b") } }
        assertEquals(listOf("-", "-"), resumes.toList())
        c.stop()
    }

    @Test fun netChangeDuringTurnReroutes() = runBlocking {
        // S02-F1：回复进行中切网，等回合结束才断；以前这次断开不带「切网」原因，下一轮直连回旧网络上的入口
        val a = FakeCore("a"); up(a); up(FakeCore("b"))
        val resumes = CopyOnWriteArrayList<String?>()
        val c = client(creds = { cl ->
            resumes += cl.takeResume() ?: "-"
            Credentials(server.url("/v1/ws").toString().replace("http", "ws"), "tok", "node-1", base = base())
        })
        c.start()
        withTimeout(5_000) { c.state.first { it == ConnState.Connected("a") } }
        val r = c.request("chat.stream", dev.yoli.pam.proto.jsonOf("text" to "hi"))
        assertEquals("s1", r.str("session_id"))
        c.forceReconnect() // 回复中：先不断，只提交 NetworkCheck
        delay(300)
        assertEquals(ConnState.Connected("a"), c.state.value)
        a.ws!!.send("""{"type":"event","event":"delta.turn_done","payload":{"session_id":"s1"},"seq":1}""")
        withTimeout(5_000) { c.state.first { it == ConnState.Connected("b") } }
        assertEquals(listOf("-", "-"), resumes.toList()) // 断开后重新选路，不直连回旧网络上的入口
        c.stop()
    }

    // ---------- 「等了多久」 ----------
    @Test fun downClockRestartsOnForegroundOrRetry() = runBlocking {
        val a = FakeCore("a")
        up(a)
        val c = client()
        assertEquals(1_000L, c.downSince.value)
        c.start()
        withTimeout(5_000) { c.state.first { it == ConnState.Connected("a") } }
        assertEquals(0L, c.downSince.value) // 连着
        wall.set(5_000)
        a.ws!!.close(1012, null)
        withTimeout(5_000) { c.state.first { it !is ConnState.Connected } }
        assertEquals(5_000L, c.downSince.value) // 从断开那一刻算
        wall.set(305_000) // 进程在后台被冻了 5 分钟
        assertEquals(5_000L, c.downSince.value)
        c.reconnectNow() // 回前台（MainActivity.onStart）/ 网络恢复 / 点「立即重试」
        assertEquals(305_000L, c.downSince.value) // 重新起算：界面不会一打开就是「暂时连不上」
        c.stop()
    }

    @Test fun uiThresholds() {
        assertEquals(5_000L, CONN_QUIET_MS)
        // Core 重启：连接被拒，一两秒内就失败 3 次——还不算连不上
        assertFalse(connUnreachable(ConnState.Waiting(3, 1_000, "refused"), 6_000))
        assertFalse(connUnreachable(ConnState.Connecting(4), 15_000))
        assertTrue(connUnreachable(ConnState.Waiting(CONN_UNREACHABLE_FAILS, 4_000, "refused"), 8_000))
        assertTrue(connUnreachable(ConnState.Connecting(1), CONN_UNREACHABLE_MS))
        assertTrue(connUnreachable(ConnState.AuthFailed("bad"), 0))
        // 启动时从没连上过的那一页沿用原门槛（15 s / 3 次）
        assertTrue(connUnreachable(ConnState.Waiting(3, 1_000, "refused"), 6_000, CONN_LAUNCH_MS, CONN_LAUNCH_FAILS))
        assertTrue(connUnreachable(ConnState.Connecting(1), 15_000, CONN_LAUNCH_MS, CONN_LAUNCH_FAILS))
    }
}

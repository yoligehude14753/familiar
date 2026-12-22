// net/BulkConn.kt：第二条加密连接（X41）。Core 是 MockWebServer 上的 Noise 对端：收 hello（mode=bulk + 票据 + 设备 id）、回 hello_ok{mode:"bulk"}。
// 验：握手字段；中继地址带 ?kind=bulk、其他入口不带；复用同一条；空闲且没有在途流才关、关后再用重新取票；
// 断线后下一次取新票重连（续传会话照原偏移接着传，由 Uploads 的服务端 offset 对齐）；取不到票 / 旧 Core（unknown_method）退回 null、不反复试。
package dev.yoli.pam.net

import com.google.crypto.tink.subtle.X25519
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.OkHttpClient
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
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
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

class BulkConnTest {
    private val server = MockWebServer()
    private val coreS = X25519.generatePrivateKey()
    private val pin = X25519.publicFromPrivate(coreS)
    private val hellos = CopyOnWriteArrayList<JsonObject>()
    private val sockets = CopyOnWriteArrayList<WebSocket>()
    private val http = OkHttpClient.Builder().readTimeout(0, TimeUnit.SECONDS).build()

    private fun fakeCore() = MockResponse().withWebSocketUpgrade(object : WebSocketListener() {
        val hs = NoiseXX.Handshake(false, coreS)
        var step = 0
        override fun onOpen(webSocket: WebSocket, response: okhttp3.Response) { sockets += webSocket }
        override fun onClosing(webSocket: WebSocket, code: Int, reason: String) { webSocket.close(code, null) }
        override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
            val b = bytes.toByteArray()
            when (step++) {
                0 -> { hs.read(b); webSocket.send(hs.write("{}".toByteArray()).toByteString()) }
                1 -> {
                    val hello = hs.read(b)
                    hellos += Json.parseToJsonElement(String(hello)) as JsonObject
                    val (tx, _) = hs.split()
                    webSocket.send(tx.encrypt(ByteArray(0), byteArrayOf(1) + """{"type":"hello_ok","mode":"bulk","idle_s":60}""".toByteArray()).toByteString())
                }
            }
        }
    })

    @Before fun up() { BulkConn.bind(null); BulkConn.idleMs = BulkConn.IDLE_MS; BulkConn.clock = System::currentTimeMillis; server.start() }
    @After fun down() { BulkConn.bind(null); BulkConn.idleMs = BulkConn.IDLE_MS; BulkConn.clock = System::currentTimeMillis; server.shutdown() }

    private val n = AtomicInteger()
    private fun target(path: String = "/v1/noise", ticket: () -> String = { "tk${n.incrementAndGet()}" }) =
        BulkConn.Target(http, "ws://127.0.0.1:${server.port}$path", pin, "phone-1", ticket)

    @Test fun helloCarriesModeTicketAndDevice() {
        server.enqueue(fakeCore())
        BulkConn.bind(target())
        assertNotNull(BulkConn.tunnel())
        val h = hellos.single()
        assertEquals("hello", h["type"]!!.jsonPrimitive.content)
        assertEquals("bulk", h["mode"]!!.jsonPrimitive.content)
        assertEquals("tk1", h["ticket"]!!.jsonPrimitive.content)
        assertEquals("phone-1", h["node_id"]!!.jsonPrimitive.content)
        assertFalse("传输连接的 hello 不带令牌", h.containsKey("access_token"))
    }

    @Test fun relayUrlGetsKindBulkOthersDoNot() {
        assertEquals("wss://r.example/h/abcdefghijklmnop/v1/noise?kind=bulk", BulkConn.urlFor("wss://r.example/h/abcdefghijklmnop/v1/noise"))
        assertEquals("ws://203.0.113.9:28810/v1/noise", BulkConn.urlFor("ws://203.0.113.9:28810/v1/noise"))
        server.enqueue(fakeCore())
        BulkConn.bind(target("/h/abcdefghijklmnop/v1/noise"))
        assertNotNull(BulkConn.tunnel())
        assertEquals("/h/abcdefghijklmnop/v1/noise?kind=bulk", server.takeRequest(5, TimeUnit.SECONDS)!!.path)
    }

    @Test fun reusesTheOpenConnection() {
        server.enqueue(fakeCore())
        BulkConn.bind(target())
        val a = BulkConn.tunnel()
        assertTrue(a === BulkConn.tunnel())
        assertEquals(1, hellos.size)
    }

    @Test fun closesWhenIdleThenReopensWithANewTicket() {
        server.enqueue(fakeCore()); server.enqueue(fakeCore())
        // 同一配置（idleMs=100）下用可控时钟验证临界边界：t0 使用，t0+99 保持，t0+100 关闭，再用取新票得新 Tunnel。
        val t0 = 1_000_000L
        BulkConn.idleMs = 100
        BulkConn.clock = { t0 }
        try {
            BulkConn.bind(target())
            val a = BulkConn.tunnel()!!
            BulkConn.sweep(t0 + 99)
            assertTrue("没到空闲时间不关", BulkConn.isOpen())
            BulkConn.sweep(t0 + 100)
            assertFalse("空闲到了就关", BulkConn.isOpen())
            val b = BulkConn.tunnel()!!
            assertFalse(a === b)
            assertEquals(listOf("tk1", "tk2"), hellos.map { it["ticket"]!!.jsonPrimitive.content }) // 每次重连一张新票
            BulkConn.touch(b)
        } finally {
            BulkConn.clock = System::currentTimeMillis
            BulkConn.idleMs = BulkConn.IDLE_MS
        }
    }

    @Test fun peerDropFailsInFlightAndNextUseReconnects() {
        server.enqueue(fakeCore()); server.enqueue(fakeCore())
        val before = BulkConn.opened
        BulkConn.bind(target())
        assertNotNull(BulkConn.tunnel())
        sockets.first().close(1001, "bye") // Core 那边断了（网络 / 重启）
        val end = System.currentTimeMillis() + 5_000
        while (BulkConn.isOpen() && System.currentTimeMillis() < end) Thread.sleep(20)
        assertFalse(BulkConn.isOpen())
        assertNotNull(BulkConn.tunnel())
        assertEquals(2, BulkConn.opened - before)
        assertEquals("tk2", hellos.last()["ticket"]!!.jsonPrimitive.content)
    }

    @Test fun oldCoreWithoutTicketMethodFallsBackAndIsNotRetried() {
        val asked = AtomicInteger()
        BulkConn.bind(target { asked.incrementAndGet(); throw RpcException("unknown_method") })
        assertNull(BulkConn.tunnel())
        assertNull(BulkConn.tunnel())
        assertEquals("旧 Core 不再反复取票", 1, asked.get())
        BulkConn.bind(target { "x" }) // 换了一条聊天连接（可能是新 Core）：记号清掉
        assertEquals(0, hellos.size)
    }

    @Test fun refusedHelloGivesNull() {
        server.enqueue(MockResponse().withWebSocketUpgrade(object : WebSocketListener() {
            val hs = NoiseXX.Handshake(false, coreS)
            var step = 0
            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) { webSocket.close(code, null) }
            override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                val b = bytes.toByteArray()
                when (step++) {
                    0 -> { hs.read(b); webSocket.send(hs.write("{}".toByteArray()).toByteString()) }
                    1 -> {
                        hs.read(b)
                        val (tx, _) = hs.split()
                        webSocket.send(tx.encrypt(ByteArray(0), byteArrayOf(1) + """{"type":"error","error":{"code":"unauthorized","message":"x"}}""".toByteArray()).toByteString())
                    }
                }
            }
        }))
        BulkConn.bind(target())
        assertNull(BulkConn.tunnel())
        assertFalse(BulkConn.isOpen())
    }

    @Test fun noChatConnectionMeansNoSecondConnection() {
        assertNull(BulkConn.tunnel())
    }

    // 取票最长 10 s、握手最长 15 s：这期间聊天连接断开要能立刻解绑（CoreClient.connectOnce 的 finally 调 bind(null)），
    // 不能被开连接的人占着锁，否则重连被拖慢；开连接的人做完发现聊天连接已经换了，丢弃自己开的那条
    private fun inBackground(block: () -> Unit): Thread = Thread(block).also { it.isDaemon = true; it.start() }

    @Test fun bindIsNotBlockedWhileATicketIsBeingFetched() {
        server.enqueue(fakeCore())
        val inTicket = java.util.concurrent.CountDownLatch(1)
        val release = java.util.concurrent.CountDownLatch(1)
        BulkConn.bind(target(ticket = { inTicket.countDown(); release.await(10, TimeUnit.SECONDS); "slow" }))
        var got: Tunnel? = null
        val opener = inBackground { got = BulkConn.tunnel() }
        assertTrue(inTicket.await(5, TimeUnit.SECONDS))
        val binder = inBackground { BulkConn.bind(null) }
        binder.join(2_000)
        assertFalse("取票期间 bind 不能被卡住", binder.isAlive)
        release.countDown()
        opener.join(10_000)
        assertNull("聊天连接已换，旧连接上开出来的传输连接要丢弃", got)
        assertFalse(BulkConn.isOpen())
    }

    @Test fun statusCallsAreNotBlockedWhileOpening() {
        val inTicket = java.util.concurrent.CountDownLatch(1)
        val release = java.util.concurrent.CountDownLatch(1)
        BulkConn.bind(target(ticket = { inTicket.countDown(); release.await(10, TimeUnit.SECONDS); throw java.io.IOException("no ticket") }))
        val opener = inBackground { BulkConn.tunnel() }
        assertTrue(inTicket.await(5, TimeUnit.SECONDS))
        val probe = inBackground { BulkConn.isOpen(); BulkConn.touch(null); BulkConn.sweep() }
        probe.join(2_000)
        assertFalse("开连接期间 isOpen / touch / sweep 不能被卡住", probe.isAlive)
        release.countDown()
        opener.join(10_000)
        assertFalse(BulkConn.isOpen())
    }
}

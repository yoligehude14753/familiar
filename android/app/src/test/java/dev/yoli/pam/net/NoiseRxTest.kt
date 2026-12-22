// Noise 入站活动登记：只在成功解密且块有效后回调 onRx；未完结大帧每块记一次、完整帧只再分发一次、流块不重复记。
package dev.yoli.pam.net

import com.google.crypto.tink.subtle.X25519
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
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

class NoiseRxTest {
    private val server = MockWebServer()
    private val coreS = X25519.generatePrivateKey()
    private val pin = X25519.publicFromPrivate(coreS)
    private val handshake = CountDownLatch(1)
    @Volatile private var serverWs: WebSocket? = null
    @Volatile private var tx: NoiseXX.CipherState? = null
    @Volatile private var rx: NoiseXX.CipherState? = null
    @Volatile private var serverError: Throwable? = null

    @Before fun up() {
        server.enqueue(MockResponse().withWebSocketUpgrade(object : WebSocketListener() {
            val hs = NoiseXX.Handshake(false, coreS)
            var step = 0
            override fun onOpen(webSocket: WebSocket, response: Response) { serverWs = webSocket }
            override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                try {
                    val b = bytes.toByteArray()
                    when (step++) {
                        0 -> { hs.read(b); webSocket.send(hs.write("{}".toByteArray()).toByteString()) }
                        1 -> { hs.read(b); val (a, c) = hs.split(); tx = a; rx = c; handshake.countDown() }
                        else -> rx!!.decrypt(ByteArray(0), b) // 保持 nonce 顺序
                    }
                } catch (t: Throwable) { serverError = t }
            }
        }))
        server.start()
    }

    @After fun down() { runCatching { serverWs?.cancel() }; runCatching { server.shutdown() } }

    private fun waitFor(ms: Long, cond: () -> Boolean): Boolean { val end = System.currentTimeMillis() + ms; while (System.currentTimeMillis() < end) { if (cond()) return true; Thread.sleep(10) }; return cond() }

    @Test fun rxCountsValidDecryptedBlocksOnlyAndHandlesSplitAndStreamWithinOneBlockEach() {
        val rxCount = AtomicInteger(0)
        val streamCount = AtomicInteger(0)
        val messages = CopyOnWriteArrayList<String>()
        val failed = CountDownLatch(1)
        val sock = NoiseWebSocket(OkHttpClient(), server.url("/v1/noise").toString().replace("http", "ws"), pin, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) { webSocket.send("hello") }
            override fun onMessage(webSocket: WebSocket, text: String) { messages += text }
            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) { failed.countDown() }
        })
        assertTrue(handshake.await(5, TimeUnit.SECONDS))
        sock.onRx = { rxCount.incrementAndGet() }
        sock.onStream = { streamCount.incrementAndGet() }

        val json = """{"type":"event","event":"x","payload":{"text":"你好"}}""".toByteArray()
        val cut = json.size / 2
        val txState = tx!!
        // 同一应用帧拆成两个合法 Noise 块：未完结块也应在成功解密后登记一次活动，但暂不分发完整消息
        assertTrue(serverWs!!.send(txState.encrypt(ByteArray(0), byteArrayOf(0) + json.copyOfRange(0, cut)).toByteString()))
        assertTrue(waitFor(3_000) { rxCount.get() == 1 })
        assertEquals(0, messages.size)
        assertTrue(serverWs!!.send(txState.encrypt(ByteArray(0), byteArrayOf(1) + json.copyOfRange(cut, json.size)).toByteString()))
        assertTrue(waitFor(3_000) { rxCount.get() == 2 && messages.size == 1 })
        assertEquals(String(json), messages.single())

        // 隧道流块只由成功解密块回调记一次，onStream 不再重复记
        assertTrue(serverWs!!.send(txState.encrypt(ByteArray(0), byteArrayOf(4) + byteArrayOf(0, 0, 0, 1, 5, 9, 9)).toByteString()))
        assertTrue(waitFor(3_000) { rxCount.get() == 3 && streamCount.get() == 1 })

        // 错误密文：解密失败绝不能延续健康 / 计入有效进度，并走失败回调
        assertTrue(serverWs!!.send(ByteString.of(*ByteArray(30) { 0x5A })))
        assertTrue(failed.await(3, TimeUnit.SECONDS))
        assertEquals(3, rxCount.get())
        assertEquals(1, streamCount.get())
        assertEquals(null, serverError)
        assertNotNull(sock)
    }
}

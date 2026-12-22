// NoiseWebSocket.sendStreamBounded（聊天连接上的隧道上传，net/Noise.kt）：慢线路（限速 socket 模拟 100 KB/s 上行）上传期间，控制帧（ping / 聊天消息）不能排在整个上传后面。
// 2026-11-16 Note 13 Pro：隧道一次往 OkHttp 的先进先出队列塞 4 MB，排在后面的 ping 要等 20–40 s，端上「首包 6 s + 探测 3 s」把线路判死、换路。
// 现在聊天连接上只留 BACKLOG_MAX（64 KB）的发送队列，更大的文件（≥ bulk_min_mb）另开第二条连接（BulkConn）。这里用来证明：不需要窗口测速的 BulkPacer，小文件也不挡 ping。
// 验：A. 有界发送的上传期间，ping 时延 < 2.5 s；B. 对照：同样的上传直接 sendStream（旧行为）ping 要等好几秒；
//     C. 有界发送和控制帧交错时 Noise 的 nonce 顺序不乱、同一条流的帧按序到达；D. 连接断开后 sendStreamBounded 返回 false。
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
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.nio.ByteBuffer
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

class NoisePriorityTest {
    private val server = MockWebServer()
    private val coreS = X25519.generatePrivateKey()
    private val pin = X25519.publicFromPrivate(coreS)
    /** (到达时间 ms, 描述)：服务端按序解密后记下每一块：text:<内容> 或 stream:<sid>:<kind>:<序号> */
    private val seen = CopyOnWriteArrayList<Pair<Long, String>>()
    private val helloAck = CountDownLatch(1)
    private var sock: NoiseWebSocket? = null
    @Volatile private var decryptError: Throwable? = null

    @Before fun up() {
        server.enqueue(MockResponse().withWebSocketUpgrade(object : WebSocketListener() {
            val hs = NoiseXX.Handshake(false, coreS)
            var tx: NoiseXX.CipherState? = null; var rx: NoiseXX.CipherState? = null; var step = 0
            val t0 = System.nanoTime()
            override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                try {
                    val b = bytes.toByteArray()
                    when (step++) {
                        0 -> { hs.read(b); webSocket.send(hs.write("{}".toByteArray()).toByteString()) }
                        1 -> {
                            hs.read(b); hs.split().let { (a, c) -> tx = a; rx = c }
                            webSocket.send(tx!!.encrypt(ByteArray(0), byteArrayOf(1) + """{"type":"hello_ok"}""".toByteArray()).toByteString())
                        }
                        else -> {
                            val pt = rx!!.decrypt(ByteArray(0), b) // nonce 顺序不对这里就抛
                            val ms = (System.nanoTime() - t0) / 1_000_000
                            if (pt[0].toInt() and 4 != 0) {
                                val f = pt.copyOfRange(1, pt.size)
                                val sid = ByteBuffer.wrap(f).int; val kind = f[4].toInt()
                                val seq = if (kind == Tunnel.BODY && f.size >= 9) ByteBuffer.wrap(f, 5, 4).int else -1
                                seen += ms to "stream:$sid:$kind:$seq"
                            } else seen += ms to "text:" + String(pt, 1, pt.size - 1)
                        }
                    }
                } catch (e: Throwable) { decryptError = e }
            }
        }))
        server.start()
    }

    @After fun down() { sock?.cancel(); server.shutdown() }

    private fun connect(bps: Long): NoiseWebSocket {
        val http = OkHttpClient.Builder().apply { if (bps > 0) socketFactory(SlowLinkSocketFactory(bps)) }.readTimeout(0, TimeUnit.SECONDS).build()
        val s = NoiseWebSocket(http, "ws://127.0.0.1:${server.port}/v1/noise", pin, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) { webSocket.send("""{"type":"hello"}""") }
            override fun onMessage(webSocket: WebSocket, text: String) { helloAck.countDown() }
        })
        sock = s
        assertTrue("握手", helloAck.await(10, TimeUnit.SECONDS))
        return s
    }

    private fun bulkFrame(sid: Int, seq: Int, size: Int = 16 * 1024) =
        Tunnel.frame(sid, Tunnel.BODY, ByteBuffer.allocate(size).putInt(seq).array())

    private fun waitFor(ms: Long, cond: () -> Boolean): Boolean { val end = System.currentTimeMillis() + ms; while (System.currentTimeMillis() < end) { if (cond()) return true; Thread.sleep(10) }; return cond() }

    /** 上传 [total] 字节的同时（1 s 后）发一个 ping，返回 ping 从发出到服务端收到的毫秒数 */
    private fun pingLatencyDuringUpload(s: NoiseWebSocket, total: Int, viaBulk: Boolean): Long {
        val frames = total / (16 * 1024)
        val up = Thread {
            for (i in 0 until frames) {
                val f = bulkFrame(1, i)
                if (viaBulk) { if (!s.sendStreamBounded(f)) return@Thread } else { while (s.queueSize() > 4L * 1024 * 1024) Thread.sleep(20); s.sendStream(f) }
            }
        }.also { it.isDaemon = true; it.start() }
        Thread.sleep(1000)
        val sentAt = System.nanoTime()
        assertTrue(s.send("ping"))
        assertTrue("ping 在 25 s 内没到", waitFor(25_000) { seen.any { it.second == "text:ping" } })
        val ms = (System.nanoTime() - sentAt) / 1_000_000
        println("ping 时延 $ms ms（viaBulk=$viaBulk）")
        up.interrupt()
        return ms
    }

    @Test fun pingIsNotStuckBehindBulkUpload() {
        val s = connect(bps = 100 * 1024L)
        val ms = pingLatencyDuringUpload(s, total = 800 * 1024, viaBulk = true)
        assertTrue("ping 排在大上传后面等了 $ms ms（该 < 2500）", ms < 2_500)
        assertEquals(null, decryptError)
    }

    @Test fun baselineFifoQueueBlocksPingForSeconds() {
        // 对照：旧行为（大块数据直接进 OkHttp 的先进先出队列）ping 要等整个上传
        val s = connect(bps = 100 * 1024L)
        val ms = pingLatencyDuringUpload(s, total = 800 * 1024, viaBulk = false)
        assertTrue("旧行为下 ping 只等了 $ms ms：限速没把线路压慢，测试没有意义", ms > 4_000)
    }

    @Test fun orderAndNonceStayConsistentWithInterleavedControl() {
        val s = connect(bps = 0)
        val n = 200
        val up = Thread { for (i in 0 until n) assertTrue(s.sendStreamBounded(bulkFrame(7, i, 4096))); s.sendStream(Tunnel.frame(7, Tunnel.END)) }.also { it.start() }
        for (i in 0 until 50) { assertTrue(s.send("c$i")); Thread.sleep(2) }
        up.join()
        assertTrue(waitFor(10_000) { seen.any { it.second == "stream:7:${Tunnel.END}:-1" } && seen.any { it.second == "text:c49" } })
        val bodies = seen.map { it.second }.filter { it.startsWith("stream:7:${Tunnel.BODY}:") }.map { it.substringAfterLast(':').toInt() }
        assertEquals((0 until n).toList(), bodies) // 同一条流按序，一块不丢
        val order = seen.map { it.second }
        assertTrue("END 必须在最后一块 BODY 之后", order.indexOf("stream:7:${Tunnel.END}:-1") > order.indexOfLast { it.startsWith("stream:7:${Tunnel.BODY}:") })
        assertEquals((0 until 50).map { "text:c$it" }, order.filter { it.startsWith("text:c") }) // 控制帧也按序
        assertEquals(null, decryptError) // nonce 顺序没乱
    }

    @Test fun backlogStaysBoundedWhileUploading() {
        val s = connect(bps = 50 * 1024L)
        var peak = 0L
        val up = Thread { for (i in 0 until 40) { if (!s.sendStreamBounded(bulkFrame(9, i))) return@Thread } }.also { it.isDaemon = true; it.start() }
        val end = System.currentTimeMillis() + 3_000
        while (System.currentTimeMillis() < end) { peak = maxOf(peak, s.controlBacklog()); Thread.sleep(5) }
        up.interrupt()
        assertTrue("发送队列最高 $peak 字节，应不超过 BACKLOG_MAX + 一块", peak <= BACKLOG_MAX + 17 * 1024)
    }

    @Test fun sendStreamBoundedFailsAfterClose() {
        val s = connect(bps = 0)
        assertTrue(s.sendStreamBounded(bulkFrame(1, 0)))
        s.cancel()
        assertFalse(s.sendStreamBounded(bulkFrame(1, 1)))
    }
}

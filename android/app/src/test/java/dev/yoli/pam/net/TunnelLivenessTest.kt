// CoreClient 存活检测 + Noise 隧道：隧道的流帧也算入站存活。
// 0.3.9 OTA（117 MB 安装包经隧道下载）反复失败的原因：pong 排在 Core 待发的流数据后面，慢链路上 3 s 到不了，
// 而存活检测只认文本帧，于是把正在收数据的连接判死（每次都断在 25 s 心跳 + 3 s），隧道里的下载跟着断。
// 这里 MockWebServer 扮演 Core 的 /v1/noise：收到 ping 不回 pong；streams=true 时改回一帧隧道流数据。
package dev.yoli.pam.net

import com.google.crypto.tink.subtle.X25519
import dev.yoli.pam.proto.Backoff
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import okhttp3.OkHttpClient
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
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.concurrent.atomic.AtomicInteger

class TunnelLivenessTest {
    private val server = MockWebServer()
    private val coreS = X25519.generatePrivateKey()
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val conns = AtomicInteger(0)
    private val pings = AtomicInteger(0)

    /** 每条连接一个响应方握手；hello → hello_ok；ping 不回 pong，[streams] 时回一帧流数据（没人认领的 stream_id，Tunnel 直接丢掉） */
    private fun core(streams: Boolean) = object : WebSocketListener() {
        val hs = NoiseXX.Handshake(false, coreS)
        var tx: NoiseXX.CipherState? = null; var rx: NoiseXX.CipherState? = null; var step = 0
        override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
            val b = bytes.toByteArray()
            when (step++) {
                0 -> { hs.read(b); webSocket.send(hs.write("{}".toByteArray()).toByteString()) }
                1 -> {
                    hs.read(b); hs.split().let { (a, c) -> tx = a; rx = c }
                    webSocket.send(tx!!.encrypt(ByteArray(0), byteArrayOf(1) + """{"type":"hello_ok","core_id":"x","seq":0}""".toByteArray()).toByteString())
                }
                else -> {
                    val pt = rx!!.decrypt(ByteArray(0), b)
                    if (pt[0].toInt() and 4 != 0 || !String(pt, 1, pt.size - 1).contains("\"ping\"")) return
                    pings.incrementAndGet()
                    if (streams) webSocket.send(tx!!.encrypt(ByteArray(0), byteArrayOf(5) + Tunnel.frame(99, Tunnel.DATA, ByteArray(16))).toByteString())
                }
            }
        }
    }

    private fun start(streams: Boolean): CoreClient {
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse { conns.incrementAndGet(); return MockResponse().withWebSocketUpgrade(core(streams)) }
        }
        server.start()
        val seq = object : CoreClient.SeqStore { override var lastSeq: Long = 0 }
        return CoreClient(OkHttpClient(), scope,
            credentials = { Credentials(server.url("/v1/noise").toString().replace("http", "ws"), "tok", "node-1", pin = X25519.publicFromPrivate(coreS)) },
            refreshAuth = { false }, seqStore = seq, pingIntervalMs = 100, pongTimeoutMs = 150, backoff = Backoff(initialMs = 50, maxMs = 200),
        ).also { it.start() }
    }

    @After fun down() { scope.cancel(); Tunnel.set(null, null); runCatching { server.close() } } // 服务端 WS 不回关闭帧，关闭超时不算失败

    @Test fun streamFramesKeepConnectionAlive() = runBlocking {
        val c = start(streams = true)
        withTimeout(5_000) { c.state.first { it == ConnState.Connected("x") } }
        delay(1_500) // 好几轮 ping：都没有 pong，只有流帧
        assertTrue("pings=${pings.get()}", pings.get() >= 3)
        assertEquals(ConnState.Connected("x"), c.state.value)
        assertEquals(1, conns.get()) // 没被判死重连
        c.stop()
    }

    @Test fun silentConnectionStillJudgedDead() = runBlocking {
        val c = start(streams = false) // 对照：既没 pong 也没流帧，照旧判死重连
        withTimeout(5_000) { c.state.first { it == ConnState.Connected("x") } }
        withTimeout(5_000) { while (conns.get() < 2) delay(50) }
        c.stop()
    }
}

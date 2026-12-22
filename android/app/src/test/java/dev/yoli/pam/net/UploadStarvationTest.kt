// CoreClient + Noise 隧道：慢线路（限速代理 100 KB/s 上行）上传大文件期间，连接不被判死、心跳照常到 Core。
// 2026-11-16 Note 13 Pro：上传 ingest/media（约 9.6 MB）和聊天共用同一条 Noise WebSocket，ping 排在整个上传后面，
// 端上「首包 6 s + 探测 3 s」「ping 没回」把线路判死，约每分钟断一次。这里的 Core 是 MockWebServer：回 pong、收上传的 BODY、END 后回 200。
// 验：上传进行中 Core 每个心跳周期都收到 ping（不是等整个上传发完才到）；整个上传期间连接数始终为 1；上传最终完整到达。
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
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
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
import java.nio.ByteBuffer
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicLong

class UploadStarvationTest {
    private val server = MockWebServer()
    private val coreS = X25519.generatePrivateKey()
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val conns = AtomicInteger(0)
    private val pingAt = CopyOnWriteArrayList<Long>() // 服务端收到每个 ping 的时间（System.nanoTime / 1e6）
    private val bodyBytes = AtomicLong(0)

    private fun ms() = System.nanoTime() / 1_000_000

    private fun core() = object : WebSocketListener() {
        val hs = NoiseXX.Handshake(false, coreS)
        var tx: NoiseXX.CipherState? = null; var rx: NoiseXX.CipherState? = null; var step = 0
        fun text(ws: WebSocket, s: String) = ws.send(tx!!.encrypt(ByteArray(0), byteArrayOf(1) + s.toByteArray()).toByteString())
        fun stream(ws: WebSocket, sid: Int, kind: Int, p: ByteArray = ByteArray(0)) = ws.send(tx!!.encrypt(ByteArray(0), byteArrayOf(5) + Tunnel.frame(sid, kind, p)).toByteString())
        override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
            val b = bytes.toByteArray()
            when (step++) {
                0 -> { hs.read(b); webSocket.send(hs.write("{}".toByteArray()).toByteString()) }
                1 -> { hs.read(b); hs.split().let { (a, c) -> tx = a; rx = c }; text(webSocket, """{"type":"hello_ok","core_id":"x","seq":0,"client_config":{"values":{"tunnel":{"deny":["/v1/ws","/v1/auth/","/v1/health"]}},"rev":"t"}}""") }
                else -> {
                    val pt = rx!!.decrypt(ByteArray(0), b)
                    if (pt[0].toInt() and 4 == 0) {
                        if (String(pt, 1, pt.size - 1).contains("\"ping\"")) { pingAt += ms(); text(webSocket, """{"type":"pong"}""") }
                        return
                    }
                    val f = pt.copyOfRange(1, pt.size); val sid = ByteBuffer.wrap(f).int; val kind = f[4].toInt()
                    when (kind) {
                        Tunnel.BODY -> bodyBytes.addAndGet((f.size - 5).toLong())
                        Tunnel.END -> {
                            stream(webSocket, sid, Tunnel.RES, """{"status":200,"headers":[["Content-Length","2"]]}""".toByteArray())
                            stream(webSocket, sid, Tunnel.DATA, "ok".toByteArray()); stream(webSocket, sid, Tunnel.FIN)
                        }
                    }
                }
            }
        }
    }

    @After fun down() { scope.cancel(); Tunnel.set(null, null); runCatching { server.close() } }

    @Test fun uploadOnSlowLinkKeepsHeartbeatAndConnection() = runBlocking {
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse { conns.incrementAndGet(); return MockResponse().withWebSocketUpgrade(core()) }
        }
        server.start()
        val seq = object : CoreClient.SeqStore { override var lastSeq: Long = 0 }
        val ws = OkHttpClient.Builder().socketFactory(SlowLinkSocketFactory(100 * 1024L)).build()
        val c = CoreClient(ws, scope,
            credentials = { Credentials("ws://127.0.0.1:${server.port}/v1/noise", "tok", "node-1", pin = X25519.publicFromPrivate(coreS)) },
            refreshAuth = { false }, seqStore = seq, pingIntervalMs = 400, pongTimeoutMs = 1_500, backoff = Backoff(initialMs = 50, maxMs = 200),
        ).also { it.start() }
        withTimeout(10_000) { c.state.first { it == ConnState.Connected("x") } }

        val http = OkHttpClient.Builder().addInterceptor(Tunnel.interceptor).readTimeout(0, TimeUnit.SECONDS).build()
        val total = 1_200 * 1024
        val body = ByteArray(total) { (it * 31).toByte() }
        val t0 = ms()
        val up = Thread {
            http.newCall(Request.Builder().url("http://127.0.0.1:${server.port}/v1/ingest/media").post(body.toRequestBody("application/octet-stream".toMediaType())).build()).execute().use { check(it.code == 200) }
        }.also { it.isDaemon = true; it.start() }

        delay(6_000) // 100 KB/s：此刻上传才发了约 600 KB，还远没发完（共 1.2 MB，要 12 s）
        assertTrue("上传应还在进行：已到 ${bodyBytes.get() / 1024} KB", bodyBytes.get() < total)
        val seen = pingAt.map { it - t0 }.filter { it in 0..6_000 }
        println("ping 到达时间（相对上传开始 ms）：$seen")
        // 旧行为：第一个 ping 排在 1.2 MB 后面，整个上传期间 Core 最多收到 1 个；现在每个心跳周期（含慢线路排队约 1 s）都该到
        assertTrue("上传期间 6 s 内 Core 只收到 ${seen.size} 个 ping（该 ≥ 3；ping 被排在上传后面了）：$seen", seen.size >= 3)
        assertTrue("相邻两个 ping 隔得太久：$seen", seen.zipWithNext { a, b -> b - a }.all { it < 4_000 })
        assertEquals(ConnState.Connected("x"), c.state.value)

        up.join(30_000)
        assertEquals(total.toLong(), bodyBytes.get()) // 完整到达
        assertEquals("整个上传期间不该重连", 1, conns.get())
        c.stop()
    }
}

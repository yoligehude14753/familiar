// net/Tunnel.kt：MockWebServer 扮演 Core 的 /v1/noise（响应方握手 + 流帧回应），OkHttp 请求经 Tunnel.interceptor 走加密通道；
// 验：GET 回应体完整、POST 请求体分块到达、对端 RESET 让请求失败、回应体半路 RESET 读到 IOException、不是这台 Core 的地址不走隧道；WS 流（云电脑画面经中继）收发与关闭。
package dev.yoli.pam.net

import com.google.crypto.tink.subtle.X25519
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okio.ByteString
import okio.ByteString.Companion.toByteString
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer

class TunnelTest {
    private val server = MockWebServer()
    private val coreS = X25519.generatePrivateKey()
    private val bodies = java.util.concurrent.ConcurrentHashMap<Int, ByteArrayOutputStream>()
    private val wsHeads = java.util.concurrent.ConcurrentHashMap<Int, String>()
    /** Core 这边收到的 HTTP 流 ACK 字节数合计 */
    private val acked = java.util.concurrent.atomic.AtomicLong()
    /** /v1/held 的流：像 Core 窗口用满那样，回应体发完先不发 FIN，等端 ACK 了才收尾 */
    private val heldStreams = java.util.concurrent.ConcurrentHashMap.newKeySet<Int>()

    @Before fun up() {
        server.enqueue(MockResponse().withWebSocketUpgrade(object : WebSocketListener() {
            val hs = NoiseXX.Handshake(false, coreS)
            var tx: NoiseXX.CipherState? = null; var rx: NoiseXX.CipherState? = null; var step = 0
            fun stream(ws: WebSocket, sid: Int, kind: Int, p: ByteArray = ByteArray(0)) =
                ws.send(tx!!.encrypt(ByteArray(0), byteArrayOf(5) + Tunnel.frame(sid, kind, p)).toByteString())
            override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                val b = bytes.toByteArray()
                when (step++) {
                    0 -> { hs.read(b); webSocket.send(hs.write("{}".toByteArray()).toByteString()) }
                    1 -> { hs.read(b); hs.split().let { (a, c) -> tx = a; rx = c }; webSocket.send(tx!!.encrypt(ByteArray(0), byteArrayOf(1) + """{"type":"hello_ok"}""".toByteArray()).toByteString()) }
                    else -> {
                        val pt = rx!!.decrypt(ByteArray(0), b)
                        if (pt[0].toInt() and 4 == 0) return
                        val f = pt.copyOfRange(1, pt.size); val sid = ByteBuffer.wrap(f).int; val kind = f[4].toInt(); val p = f.copyOfRange(5, f.size)
                        when (kind) {
                            Tunnel.REQ -> {
                                val head = String(p)
                                bodies[sid] = ByteArrayOutputStream()
                                if (head.contains("\"ws\":true")) {  // WS 流：401 地址直接拒，其余 101 后回声（二进制分两块回）
                                    if (head.contains("deny")) { stream(webSocket, sid, Tunnel.RES, """{"status":401,"headers":[]}""".toByteArray()); stream(webSocket, sid, Tunnel.FIN); return }
                                    wsHeads[sid] = head
                                    stream(webSocket, sid, Tunnel.RES, """{"status":101,"headers":[["Sec-WebSocket-Protocol","binary"]]}""".toByteArray()); return
                                }
                                if (head.contains("/v1/cut")) {  // 回应体发到一半流被 RESET（Core 那头出错 / 连接断了）
                                    stream(webSocket, sid, Tunnel.RES, """{"status":200,"headers":[]}""".toByteArray())
                                    stream(webSocket, sid, Tunnel.DATA, ByteArray(1000))
                                    stream(webSocket, sid, Tunnel.RESET, """{"code":"internal_error"}""".toByteArray()); return
                                }
                                if (head.contains("/v1/held")) {
                                    heldStreams.add(sid)
                                    stream(webSocket, sid, Tunnel.RES, """{"status":200,"headers":[],"length":300000}""".toByteArray())
                                    ByteArray(300_000).toList().chunked(60_000).forEach { stream(webSocket, sid, Tunnel.DATA, it.toByteArray()) }
                                    return
                                }
                                if (head.contains("/v1/reset")) { stream(webSocket, sid, Tunnel.RESET, """{"code":"refused_stream"}""".toByteArray()); return }
                                if (!head.contains("\"body\":true")) reply(webSocket, sid, ByteArray(300_000) { (it % 251).toByte() })
                            }
                            Tunnel.BODY -> if (wsHeads.containsKey(sid)) {
                                bodies[sid]!!.write(p, 1, p.size - 1)
                                if (p[0].toInt() and Tunnel.WS_FIN != 0) {
                                    val all = bodies[sid]!!.toByteArray(); bodies[sid]!!.reset()
                                    val k = p[0].toInt() and 0x0f
                                    val h = all.size / 2
                                    stream(webSocket, sid, Tunnel.DATA, byteArrayOf(k.toByte()) + all.copyOfRange(0, h))
                                    stream(webSocket, sid, Tunnel.DATA, byteArrayOf((k or Tunnel.WS_FIN).toByte()) + all.copyOfRange(h, all.size))
                                }
                            } else bodies[sid]!!.write(p)
                            Tunnel.ACK -> if (!wsHeads.containsKey(sid)) {
                                acked.addAndGet(ByteBuffer.wrap(p).int.toLong())
                                if (heldStreams.remove(sid)) stream(webSocket, sid, Tunnel.FIN)
                            }
                            Tunnel.END -> if (wsHeads.remove(sid) != null) stream(webSocket, sid, Tunnel.FIN) else reply(webSocket, sid, bodies[sid]!!.toByteArray().reversedArray())
                        }
                    }
                }
            }
            fun reply(ws: WebSocket, sid: Int, body: ByteArray) {
                stream(ws, sid, Tunnel.RES, """{"status":200,"headers":[["Content-Type","application/octet-stream"]],"length":${body.size}}""".toByteArray())
                body.toList().chunked(60_000).forEach { stream(ws, sid, Tunnel.DATA, it.toByteArray()) }
                stream(ws, sid, Tunnel.FIN)
            }
        }))
        server.start()
    }

    @After fun down() { Tunnel.set(null, null); ClientConfig.resetForTest(null); server.shutdown() }

    @Test fun denyListComesFromCoreOnly() {
        assertTrue("没下发名单：一律不走隧道", ClientConfig.tunnelDenied("/v1/files/x"))
        ClientConfig.onSnapshot(Json.parseToJsonElement("""{"values":{"tunnel":{"deny":["/v1/health","/v1/auth/"]}}}""").jsonObject)
        assertTrue(ClientConfig.tunnelDenied("/v1/health"))
        assertTrue(ClientConfig.tunnelDenied("/v1/auth/login"))
        assertFalse(ClientConfig.tunnelDenied("/v1/files/x"))
        ClientConfig.onSnapshot(Json.parseToJsonElement("""{"values":{"links":{}}}""").jsonObject)
        assertTrue("下发里没有 tunnel 段：不走隧道", ClientConfig.tunnelDenied("/v1/files/x"))
    }

    @Test fun requestsGoThroughNoise() = runBlocking {
        val base = OkHttpClient()
        val opened = Channel<Unit>(1)
        val pin = X25519.publicFromPrivate(coreS)
        lateinit var sock: NoiseWebSocket
        sock = NoiseWebSocket(base, server.url("/v1/noise").toString().replace("http", "ws"), pin, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) { webSocket.send("""{"type":"hello"}""") }
            override fun onMessage(webSocket: WebSocket, text: String) { opened.trySend(Unit) }
        })
        withTimeout(5000) { opened.receive() }
        val t = Tunnel(sock); sock.onStream = t::onFrame
        val host = server.hostName + ":" + server.port
        // 排除名单只来自握手下发的 tunnel.deny（端上不留名单）：这里照 Core 的样子下发
        ClientConfig.onSnapshot(Json.parseToJsonElement("""{"values":{"tunnel":{"deny":["/v1/ws","/v1/auth/","/v1/health"]}},"rev":"t"}""").jsonObject)
        Tunnel.set(t, host)
        val http = base.newBuilder().addInterceptor(Tunnel.interceptor).build()
        val url = "http://$host"
        val got = http.newCall(Request.Builder().url("$url/v1/files/x").build()).execute().use { assertEquals(300_000L, it.body!!.contentLength()); it.body!!.bytes() } // RES 帧的 length 补成总长，进度条有总数（M54）
        assertArrayEquals(ByteArray(300_000) { (it % 251).toByte() }, got)
        val up = ByteArray(200_000) { (it * 7).toByte() }
        val echo = http.newCall(Request.Builder().url("$url/v1/files").post(up.toRequestBody("application/octet-stream".toMediaType())).build()).execute().use { it.body!!.bytes() }
        assertArrayEquals(up.reversedArray(), echo)
        val failed = runCatching { http.newCall(Request.Builder().url("$url/v1/reset").post(ByteArray(1).toRequestBody()).build()).execute() }
        assertTrue(failed.isFailure)
        // 回应体半路被 RESET：读的人要拿到 IOException，不能把半截当成完整回应（OTA 下载靠这个知道要续传）
        val cut = runCatching { http.newCall(Request.Builder().url("$url/v1/cut").build()).execute().use { it.body!!.bytes() } }
        assertTrue(cut.exceptionOrNull() is java.io.IOException)
        assertEquals(1, server.requestCount) // 只有那一条 /v1/noise 升级：其余都在隧道里，没碰网络
        // 选路探测不进隧道：要测的是那条入口本身通不通
        server.enqueue(MockResponse().setBody("""{"ok":true}"""))
        assertEquals(200, http.newCall(Request.Builder().url("$url/v1/health").build()).execute().use { it.code })
        assertEquals(2, server.requestCount)
        // 大文件直连（BulkRoute）：带 X-Pam-Bulk 的请求拦截器放行，不进隧道、走自己的 HTTP 连接
        server.enqueue(MockResponse().setBody("direct"))
        val direct = http.newCall(Request.Builder().url("$url/v1/files/x").header(BulkRoute.HEADER, "1").build()).execute().use { it.body!!.string() }
        assertEquals("direct", direct)
        assertEquals(3, server.requestCount)
    }

    @Test fun ackCountsBytesTheAppReadNotBytesReceived() = runBlocking {
        // S05-F2：收到 DATA 就 ACK 的话 Core 的窗口管不住管道；应用不读就不该有 ACK，读走了才按量回
        val base = OkHttpClient()
        val opened = Channel<Unit>(1)
        lateinit var sock: NoiseWebSocket
        sock = NoiseWebSocket(base, server.url("/v1/noise").toString().replace("http", "ws"), X25519.publicFromPrivate(coreS), object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) { webSocket.send("""{"type":"hello"}""") }
            override fun onMessage(webSocket: WebSocket, text: String) { opened.trySend(Unit) }
        })
        withTimeout(5000) { opened.receive() }
        val t = Tunnel(sock); sock.onStream = t::onFrame
        val host = server.hostName + ":" + server.port
        ClientConfig.onSnapshot(Json.parseToJsonElement("""{"values":{"tunnel":{"deny":["/v1/ws"]}},"rev":"t"}""").jsonObject)
        Tunnel.set(t, host)
        val http = base.newBuilder().addInterceptor(Tunnel.interceptor).build()
        // 用 /v1/held：FIN 之后 Core 已丢掉这条流、不再收 ACK（tunnel.py 的 _run 收尾 pop），端上也就不回；
        // 所以 ACK 只能在 FIN 之前验，桩在收到 ACK 前一直不发 FIN——读不出 ACK，bytes() 就等不到结尾
        http.newCall(Request.Builder().url("http://$host/v1/held").build()).execute().use { r ->
            Thread.sleep(500) // 300 KB 早已全部收到、进了管道，但应用一个字节没读
            assertEquals(0L, acked.get())
            r.body!!.source().timeout().timeout(10, java.util.concurrent.TimeUnit.SECONDS) // 不回 ACK 就永远等不到 FIN：读超时让用例报错而不是挂死
            assertEquals(300_000, r.body!!.bytes().size)
        }
        assertTrue("读走之后要回 ACK", acked.get() >= 256 * 1024)
    }

    @Test fun webSocketStream() = runBlocking {
        val base = OkHttpClient()
        val opened = Channel<Unit>(1)
        val sock = NoiseWebSocket(base, server.url("/v1/noise").toString().replace("http", "ws"), X25519.publicFromPrivate(coreS), object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) { webSocket.send("""{"type":"hello"}""") }
            override fun onMessage(webSocket: WebSocket, text: String) { opened.trySend(Unit) }
        })
        withTimeout(5000) { opened.receive() }
        val t = Tunnel(sock); sock.onStream = t::onFrame
        val ev = Channel<String>(16); val msgs = Channel<Pair<String?, ByteArray?>>(16)
        val sink = object : Tunnel.WsSink {
            override fun open(protocol: String) { ev.trySend("open:$protocol") }
            override fun message(text: String?, bytes: ByteArray?) { msgs.trySend(text to bytes) }
            override fun closed(code: Int) { ev.trySend("close:$code") }
        }
        val h = t.openWs("/v1/browser/websockify?task=a&access_token=x", listOf("binary"), sink)
        assertEquals("open:binary", withTimeout(5000) { ev.receive() })
        val big = ByteArray(150_000) { (it * 13).toByte() } // 大于一块：分块发、对面分两块回，拼回整条
        h.send(null, big)
        assertArrayEquals(big, withTimeout(5000) { msgs.receive() }.second)
        h.send("hi", null)
        assertEquals("hi", withTimeout(5000) { msgs.receive() }.first)
        h.close()
        assertEquals("close:1000", withTimeout(5000) { ev.receive() })
        t.openWs("/v1/ws?deny", emptyList(), sink) // 网关拒了：401 → 4401
        assertEquals("close:4401", withTimeout(5000) { ev.receive() })
        val h2 = t.openWs("/v1/ws", emptyList(), sink)
        assertEquals("open:binary", withTimeout(5000) { ev.receive() })
        t.fail() // Noise 断了：在途的 WS 流 1006
        assertEquals("close:1006", withTimeout(5000) { ev.receive() })
        h2.send("late", null) // 已关：不炸
        assertEquals(1, server.requestCount)
    }
}

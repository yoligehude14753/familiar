// W22 R3 回归：用可脚本化的 WebSocket 回调把「两条线路都已起跑」之后的竞速事件顺序钉死。
// R2-13：lan_only 错误帧 / 4403 / 切网 / 主动重试都要把在途公网 racers 从竞速集合里摘掉并取消；
// 排在后头的 hello_ok 不能把已取消的线路变回赢家，下一轮必须使用当时允许的入口。
package dev.yoli.pam.net

import dev.yoli.pam.proto.Backoff
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.collect
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger

class Rc6ReviewR3ConnectionTest {
    private val scopes = CopyOnWriteArrayList<CoroutineScope>()
    private val clients = CopyOnWriteArrayList<CoreClient>()
    private val seq = object : CoreClient.SeqStore { override var lastSeq: Long = 0 }

    private val pubA = "https://pub-a.example.test"
    private val pubB = "https://pub-b.example.test"
    private val fresh = "https://fresh.example.test"
    private val lan = "http://lan-box.local:18810"

    private fun cred(base: String, kind: String) =
        Credentials(AuthApi.wsUrl(base), "tok", "node-1", base = base, route = kind)

    private fun newScope() = CoroutineScope(SupervisorJob() + Dispatchers.IO).also { scopes += it }

    @Before fun freshState() {
        AuthApi.stats.clear()
        AuthApi.probeFail.clear()
        AuthApi.publicOnly = false
        AuthApi.debugPin = null
        AuthApi.known = emptyList()
        AuthApi.lastRefreshUnreachable = false
    }

    @After fun down() {
        clients.forEach { runCatching { it.stop() } }
        scopes.forEach { it.cancel() }
        AuthApi.stats.clear()
        AuthApi.probeFail.clear()
        AuthApi.known = emptyList()
    }

    /** 不复用底层 OkHttp 网络栈，只记录 CoreClient 创建的 WebSocket；监听器回调由用例按确定顺序逐条送入，不经过任何系统代理。 */
    private class ScriptedHttp : OkHttpClient() {
        val sockets = CopyOnWriteArrayList<ScriptedSocket>()
        override fun newWebSocket(request: Request, listener: WebSocketListener): WebSocket {
            val socket = ScriptedSocket(request, listener)
            sockets += socket
            return socket
        }
    }

    private class ScriptedSocket(val request: Request, private val listener: WebSocketListener) : WebSocket {
        val frames = CopyOnWriteArrayList<String>()
        val canceled = AtomicBoolean(false)
        private val opened = AtomicBoolean(false)
        private val response = Response.Builder()
            .request(request).protocol(Protocol.HTTP_1_1).code(101).message("Switching Protocols").build()

        override fun request(): Request = request
        override fun queueSize(): Long = 0L
        override fun send(text: String): Boolean {
            if (canceled.get()) return false
            frames += text
            return true
        }
        override fun send(bytes: ByteString): Boolean = !canceled.get()
        override fun close(code: Int, reason: String?): Boolean = true
        override fun cancel() { canceled.set(true) }

        fun open() { if (opened.compareAndSet(false, true)) listener.onOpen(this, response) }
        fun message(text: String) { listener.onMessage(this, text) }
        fun closing(code: Int, reason: String) { listener.onClosing(this, code, reason) }
    }

    private inner class Harness {
        val http = ScriptedHttp()
        val scope = newScope()
        val calls = AtomicInteger(0)
        val lanOnlyAtCall = CopyOnWriteArrayList<Boolean>()
        val states = CopyOnWriteArrayList<ConnState>()
        lateinit var client: CoreClient

        init {
            client = CoreClient(
                http, scope,
                credentials = {
                    lanOnlyAtCall += client.lanOnly
                    when (calls.incrementAndGet()) {
                        1 -> cred(pubA, "public").copy(alt = cred(pubB, "public"))
                        else -> if (client.lanOnly) cred(lan, "lan") else cred(fresh, "public")
                    }
                },
                refreshAuth = { false }, seqStore = seq,
                pingIntervalMs = 60_000, pongTimeoutMs = 2_000,
                backoff = Backoff(initialMs = 10, maxMs = 40),
                raceDelayMs = 30, helloTimeoutMs = 10_000,
            )
            clients += client
            scope.launch(start = CoroutineStart.UNDISPATCHED) { client.state.collect { states += it } }
        }
    }

    private suspend fun awaitUntil(what: String, timeoutMs: Long = 5_000, condition: () -> Boolean) {
        val deadline = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(timeoutMs)
        while (!condition()) {
            if (System.nanoTime() >= deadline) throw AssertionError("timed out waiting for $what")
            delay(5)
        }
    }

    private suspend fun Harness.awaitSocket(host: String, index: Int): ScriptedSocket {
        awaitUntil("socket #$index for $host (have ${http.sockets.map { it.request.url.host }})") {
            http.sockets.size > index && http.sockets[index].request.url.host == host
        }
        return http.sockets[index]
    }

    private suspend fun awaitHello(socket: ScriptedSocket) {
        awaitUntil("hello on ${socket.request.url}") { socket.frames.any { "\"type\":\"hello\"" in it } }
    }

    /** 首选、备用都已经真正打开并发出 hello，才由用例释放竞速事件。 */
    private suspend fun Harness.openPublicRace(): Pair<ScriptedSocket, ScriptedSocket> {
        client.start()
        val root = awaitSocket("pub-a.example.test", 0)
        root.open()
        awaitHello(root)
        val alt = awaitSocket("pub-b.example.test", 1)
        alt.open()
        awaitHello(alt)
        assertEquals(listOf(false), lanOnlyAtCall.toList())
        return root to alt
    }

    private suspend fun Harness.finishLan() {
        val lanSocket = awaitSocket("lan-box.local", 2)
        lanSocket.open()
        awaitHello(lanSocket)
        lanSocket.message("""{"type":"hello_ok","core_id":"lan-core","seq":1}""")
        awaitUntil("Connected(lan-core), now=${client.state.value}") {
            (client.state.value as? ConnState.Connected)?.coreId == "lan-core"
        }
    }

    private suspend fun Harness.finishFresh() {
        val freshSocket = awaitSocket("fresh.example.test", 2)
        freshSocket.open()
        awaitHello(freshSocket)
        freshSocket.message("""{"type":"hello_ok","core_id":"fresh-core","seq":1}""")
        awaitUntil("Connected(fresh-core), now=${client.state.value}") {
            (client.state.value as? ConnState.Connected)?.coreId == "fresh-core"
        }
    }

    @Test fun lanOnlyErrorBeforeQueuedHelloOkNeverLetsCancelledRacerWin() = runBlocking {
        val h = Harness()
        val (root, alt) = h.openPublicRace()

        // 同一连接上限制帧先入队、成功帧排在后面；两条公网线路此时都已发出 hello。
        root.message("""{"type":"error","error":{"code":"lan_only","message":"lan only"}}""")
        root.message("""{"type":"hello_ok","core_id":"pub-a","seq":1}""")
        h.finishLan()
        delay(100)

        assertEquals(lan, h.client.connectedBase)
        assertTrue(h.client.lanOnly)
        assertEquals(listOf(false, true), h.lanOnlyAtCall.toList())
        assertTrue("被 lan_only 摘掉的公网首选必须取消", root.canceled.get())
        assertTrue("同时在途的公网备用也必须取消", alt.canceled.get())
        assertEquals("只应有首轮两条公网 racer + 下一轮一条局域网连接", 3, h.http.sockets.size)
        assertEquals("迟到的公网 hello_ok 不能成为任何一次连接结果",
            listOf("lan-core"), h.states.filterIsInstance<ConnState.Connected>().map { it.coreId })
    }

    @Test fun helloOkBeforeLanOnlyErrorTearsDownPublicWinnerAndReconnectsOverLan() = runBlocking {
        val h = Harness()
        val (root, alt) = h.openPublicRace()

        // 反序：成功帧先处理，随后同一获胜连接才收到 lan_only；已连上的公网必须撤下并切回局域网。
        root.message("""{"type":"hello_ok","core_id":"pub-a","seq":1}""")
        root.message("""{"type":"error","error":{"code":"lan_only","message":"lan only"}}""")
        h.finishLan()
        delay(100)

        assertEquals(lan, h.client.connectedBase)
        assertTrue(h.client.lanOnly)
        assertEquals(listOf(false, true), h.lanOnlyAtCall.toList())
        assertTrue(root.canceled.get())
        assertTrue(alt.canceled.get())
        assertEquals(3, h.http.sockets.size)
        assertEquals("先到的公网赢家收到 lan_only 后必须断开，最终只能是局域网",
            listOf("pub-a", "lan-core"), h.states.filterIsInstance<ConnState.Connected>().map { it.coreId })
    }

    @Test fun close4403BeforeLateAlternateHelloOkRejectsBothCancelledPublicRacers() = runBlocking {
        val h = Harness()
        val (root, alt) = h.openPublicRace()

        root.closing(4403, "lan_only")
        alt.message("""{"type":"hello_ok","core_id":"pub-b","seq":1}""")
        h.finishLan()
        delay(100)

        assertEquals(lan, h.client.connectedBase)
        assertTrue(h.client.lanOnly)
        assertEquals(listOf(false, true), h.lanOnlyAtCall.toList())
        assertTrue(root.canceled.get())
        assertTrue("4403 之后在途公网备用的迟到 hello_ok 不能补位获胜", alt.canceled.get())
        assertEquals(3, h.http.sockets.size)
        assertEquals(listOf("lan-core"), h.states.filterIsInstance<ConnState.Connected>().map { it.coreId })
    }

    @Test fun networkChangedCancelsBothInFlightPublicRacersAndIgnoresLateHelloOk() = runBlocking {
        val h = Harness()
        val (root, alt) = h.openPublicRace()

        h.client.networkChanged()
        root.message("""{"type":"hello_ok","core_id":"pub-a","seq":1}""")
        alt.message("""{"type":"hello_ok","core_id":"pub-b","seq":1}""")
        h.finishFresh()
        delay(100)

        assertEquals(fresh, h.client.connectedBase)
        assertFalse(h.client.lanOnly)
        assertEquals(listOf(false, false), h.lanOnlyAtCall.toList())
        assertTrue(root.canceled.get())
        assertTrue(alt.canceled.get())
        assertEquals(3, h.http.sockets.size)
        assertEquals("切网后旧网络上的公网 racer 即使迟到成功也不能成为连接结果",
            listOf("fresh-core"), h.states.filterIsInstance<ConnState.Connected>().map { it.coreId })
    }

    @Test fun forceReconnectCancelsBothInFlightPublicRacersAndIgnoresLateHelloOk() = runBlocking {
        val h = Harness()
        val (root, alt) = h.openPublicRace()

        h.client.forceReconnect()
        root.message("""{"type":"hello_ok","core_id":"pub-a","seq":1}""")
        alt.message("""{"type":"hello_ok","core_id":"pub-b","seq":1}""")
        h.finishFresh()
        delay(100)

        assertEquals(fresh, h.client.connectedBase)
        assertFalse(h.client.lanOnly)
        assertEquals(listOf(false, false), h.lanOnlyAtCall.toList())
        assertTrue(root.canceled.get())
        assertTrue(alt.canceled.get())
        assertEquals(3, h.http.sockets.size)
        assertEquals("强制重连后旧公网 racer 即使迟到成功也不能成为连接结果",
            listOf("fresh-core"), h.states.filterIsInstance<ConnState.Connected>().map { it.coreId })
    }

    @Test fun activeRetryCancelsBothInFlightPublicRacersAndIgnoresLateHelloOk() = runBlocking {
        val h = Harness()
        val (root, alt) = h.openPublicRace()

        h.client.reconnectNow(user = true)
        root.message("""{"type":"hello_ok","core_id":"pub-a","seq":1}""")
        alt.message("""{"type":"hello_ok","core_id":"pub-b","seq":1}""")
        h.finishFresh()
        delay(100)

        assertEquals(fresh, h.client.connectedBase)
        assertFalse(h.client.lanOnly)
        assertEquals(listOf(false, false), h.lanOnlyAtCall.toList())
        assertTrue(root.canceled.get())
        assertTrue(alt.canceled.get())
        assertEquals(3, h.http.sockets.size)
        assertEquals("主动重试作废的旧公网 racer 迟到的 hello_ok 不能获胜",
            listOf("fresh-core"), h.states.filterIsInstance<ConnState.Connected>().map { it.coreId })
    }
}
